-- Parameters: minimum number of distinct observed learners, maximum results.
-- events contains one deduplicated row per learner and order.
WITH eligible AS MATERIALIZED (
    SELECT user_id, order_id, problem_id, hint_count, correct, first_action, skills
    FROM events
    WHERE original = 1 AND answer_type <> 'open_response' AND len(skills) > 0
),
expanded AS (
    SELECT user_id, order_id, problem_id, hint_count, unnest(skills) AS skill_id
    FROM eligible
),
run_starts AS (
    SELECT
        user_id,
        order_id,
        problem_id,
        hint_count,
        skill_id,
        CASE
            WHEN lag(problem_id) OVER skill_order IS DISTINCT FROM problem_id THEN order_id
        END AS run_start
    FROM expanded
    WINDOW skill_order AS (PARTITION BY user_id, skill_id ORDER BY order_id)
),
skill_successors AS (
    -- Within a given skill, the next run starts with the first different problem.
    SELECT
        user_id,
        order_id,
        problem_id,
        hint_count,
        min(run_start) OVER (
            PARTITION BY user_id, skill_id ORDER BY order_id
            ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING
        ) AS next_order_id
    FROM run_starts
),
hinted_events AS (
    -- Several anchor skills can share a successor. Reduce to one choice per anchor.
    SELECT user_id, order_id, problem_id, min(next_order_id) AS next_order_id
    FROM skill_successors
    WHERE hint_count > 0
    GROUP BY user_id, order_id, problem_id
),
outcomes AS (
    SELECT
        anchor.user_id,
        anchor.problem_id,
        CASE
            WHEN successor.order_id IS NULL THEN 'missing'
            WHEN successor.correct = 1 AND successor.first_action = 0
                AND successor.hint_count = 0 THEN 'unaided'
            WHEN successor.correct = 0 AND successor.first_action = 0 THEN 'incorrect'
            ELSE 'other'
        END AS outcome
    FROM hinted_events AS anchor
    LEFT JOIN eligible AS successor
        ON successor.user_id = anchor.user_id AND successor.order_id = anchor.next_order_id
),
problem_totals AS (
    SELECT
        problem_id,
        count(*) AS hinted,
        count(*) FILTER (WHERE outcome <> 'missing') AS observed,
        count(*) FILTER (WHERE outcome = 'missing') AS missing,
        count(*) FILTER (WHERE outcome = 'unaided') AS unaided,
        count(*) FILTER (WHERE outcome = 'incorrect') AS incorrect,
        count(*) FILTER (WHERE outcome = 'other') AS other,
        count(DISTINCT user_id) FILTER (WHERE outcome <> 'missing') AS observed_learners
    FROM outcomes
    GROUP BY problem_id
)
SELECT problem_id, hinted, observed, missing, unaided, incorrect, other, observed_learners
FROM problem_totals
WHERE observed_learners >= ?
ORDER BY unaided::DOUBLE / observed, observed DESC, problem_id
LIMIT ?
