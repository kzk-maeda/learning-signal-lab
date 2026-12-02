-- Reference for small evaluation inputs. Bind minimum observed learners, then limit.
-- The events table has one row per learner/order and contains the union of its skills.
WITH eligible AS (
    SELECT * FROM events
    WHERE original = 1 AND answer_type <> 'open_response' AND len(skills) > 0
),
paired AS (
    SELECT anchor.user_id, anchor.problem_id, followup.*
    FROM eligible AS anchor
    LEFT JOIN LATERAL (
        SELECT later.order_id, later.first_action, later.correct, later.hint_count
        FROM eligible AS later
        WHERE later.user_id = anchor.user_id
          AND later.order_id > anchor.order_id
          AND later.problem_id <> anchor.problem_id
          AND list_has_any(later.skills, anchor.skills)
        ORDER BY later.order_id
        LIMIT 1
    ) AS followup ON true
    WHERE anchor.hint_count > 0
),
counts AS (
    SELECT problem_id,
           count(*) AS hinted,
           count(order_id) AS observed,
           count(*) FILTER (WHERE first_action = 0 AND correct = 1 AND hint_count = 0) AS unaided,
           count(*) FILTER (WHERE first_action = 0 AND correct = 0) AS incorrect,
           count(DISTINCT user_id) FILTER (WHERE order_id IS NOT NULL) AS observed_learners
    FROM paired
    GROUP BY problem_id
)
SELECT problem_id, hinted, observed, hinted - observed AS missing, unaided, incorrect,
       observed - unaided - incorrect AS other, observed_learners
FROM counts
WHERE observed_learners >= ?
ORDER BY unaided::DOUBLE / observed, observed DESC, problem_id
LIMIT ?
