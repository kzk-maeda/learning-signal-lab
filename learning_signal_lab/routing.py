"""Model selection and explicitly enabled network transports."""

from contextlib import closing
from decimal import Decimal, InvalidOperation
import http.client
import json
import os
import re
from urllib.parse import urlsplit

from .report import (
    REVIEW_INSTRUCTIONS,
    BedrockErgo,
    Router,
    Stub,
    aggregate_json,
    by_result_size,
    decode_answer,
    fixed,
)


_COMPLETIONS_PATH = "/v1/chat/completions"
_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")
_MODEL_HEADER = "x-litellm-model-name"
_GROUP_HEADER = "x-litellm-model-group"
_COST_HEADER = "x-litellm-response-cost"
_RETRY_HEADER = "x-litellm-attempted-retries"
_FALLBACK_HEADER = "x-litellm-attempted-fallbacks"
_MAX_RESPONSE_BYTES = 1_048_576
_TIMEOUT = 60


class RoutingError(RuntimeError):
    """A route is unavailable or could not complete a request."""


def _require_live(allow_live: bool) -> None:
    if allow_live is not True:
        raise RoutingError("Live inference requires --allow-live.")


def _bedrock_client(region: str):
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise RoutingError("The Ergo route requires the optional boto3 package.") from None
    return boto3.client(
        "bedrock-runtime",
        region_name=region,
        config=Config(
            connect_timeout=10,
            read_timeout=_TIMEOUT,
            retries={"mode": "standard", "total_max_attempts": 1},
            ignore_configured_endpoint_urls=True,
        ),
    )


class _LazyBedrockClient:
    def __init__(self, region, allow_live):
        self.region = region
        self.allow_live = allow_live
        self.client = None

    def converse(self, **request):
        _require_live(self.allow_live)
        try:
            if self.client is None:
                self.client = _bedrock_client(self.region)
            return self.client.converse(**request)
        except RoutingError:
            raise
        except Exception as error:
            # Only the class name: provider messages may echo request details.
            raise RoutingError(
                f"Bedrock Converse request failed ({type(error).__name__})."
            ) from None


def _switchyard_endpoint(url: str | None) -> str:
    try:
        if not isinstance(url, str) or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url):
            raise ValueError
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
        is_https = parts.scheme == "https"
        is_loopback_http = parts.scheme == "http" and host in {"127.0.0.1", "::1"}
        if (not host or port == 0 or not (is_https or is_loopback_http)
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment
                or parts.path.rstrip("/") not in {"", "/v1", _COMPLETIONS_PATH}):
            raise ValueError
    except ValueError:
        raise RoutingError("Use an HTTPS Switchyard gateway URL or a loopback HTTP URL.") from None
    return f"{parts.scheme}://{parts.netloc}{_COMPLETIONS_PATH}"


def _post_json(url, body):
    parts = urlsplit(url)
    connection_type = (
        http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    )
    request_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    key = os.getenv("SWITCHYARD_API_KEY")
    if key:
        request_headers["Authorization"] = f"Bearer {key}"
    try:
        with closing(connection_type(parts.hostname, parts.port, timeout=_TIMEOUT)) as connection:
            connection.request("POST", parts.path, json.dumps(body).encode("utf-8"), request_headers)
            with closing(connection.getresponse()) as response:
                if response.status != 200:
                    raise RoutingError(f"Switchyard gateway returned HTTP {response.status}.")
                payload = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(payload) > _MAX_RESPONSE_BYTES:
                    raise RoutingError("Switchyard response exceeded the size limit.")
                headers = {
                    name: response.getheader(name)
                    for name in (
                        _MODEL_HEADER, _GROUP_HEADER, _COST_HEADER, _RETRY_HEADER, _FALLBACK_HEADER
                    )
                }
                return json.loads(payload), headers
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise RoutingError("Switchyard gateway request failed.") from None


def _reported_name(value):
    if not isinstance(value, str):
        return None
    name = value.strip()
    if name.lower() in {"none", "null", "unknown"} or not _MODEL_NAME.fullmatch(name):
        return None
    return name


def _gateway_cost(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        cost = Decimal(value)
    except InvalidOperation:
        return None
    # Keep the result representable by the evaluation's JSON numeric fields.
    if not cost.is_finite() or cost < 0 or cost.adjusted() > 100:
        return None
    return cost


def _gateway_count(value):
    return int(value) if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value) else None


class Switchyard:
    """Use a separately configured LiteLLM gateway running the Switchyard plugin."""

    backend = "switchyard"

    def __init__(self, url: str | None, group: str, *, allow_live: bool = False):
        self.url = _switchyard_endpoint(url)
        if not isinstance(group, str) or not _MODEL_NAME.fullmatch(group):
            raise RoutingError("Invalid Switchyard model group.")
        self.model_id = group
        self.allow_live = allow_live

    def answer(self, evidence):
        _require_live(self.allow_live)
        payload = aggregate_json(evidence)
        response, headers = _post_json(self.url, {
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": REVIEW_INSTRUCTIONS},
                {"role": "user", "content": payload},
            ],
            "temperature": 0,
            "max_tokens": 8192,
            "stream": False,
        })
        headers = {name.lower(): value for name, value in headers.items()}
        reported = _reported_name(headers.get(_MODEL_HEADER))
        gateway_group = _reported_name(headers.get(_GROUP_HEADER)) or ""
        if reported and reported.casefold() in {self.model_id.casefold(), gateway_group.casefold()}:
            reported = None
        retries = _gateway_count(headers.get(_RETRY_HEADER))
        fallbacks = _gateway_count(headers.get(_FALLBACK_HEADER))
        # A fallback chain can hide retries on earlier deployments.
        if fallbacks != 0:
            retries = None
        # The successful response's price does not establish the cost of earlier attempts.
        cost = _gateway_cost(headers.get(_COST_HEADER)) if retries == fallbacks == 0 else None
        try:
            text = response["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError):
            text = None
        return decode_answer(
            text, cost, retries,
            reported_model=reported,
            model_source=_MODEL_HEADER if reported else None,
        )


def make_selector(
    route: str,
    cutoff: int = 4,
    switchyard_url: str | None = None,
    switchyard_group: str = "switchyard",
    region: str = "us-east-1",
    allow_live: bool = False,
) -> Router:
    if route == "stub":
        return fixed(Stub())
    if route == "switchyard":
        _require_live(allow_live)
        return fixed(Switchyard(switchyard_url, switchyard_group, allow_live=allow_live))
    if route == "ergo":
        _require_live(allow_live)
        return fixed(BedrockErgo(_LazyBedrockClient(region, allow_live)))
    if route == "simple":
        return by_result_size(Stub(), BedrockErgo(_LazyBedrockClient(region, allow_live)), cutoff)
    raise RoutingError("Unknown model route.")
