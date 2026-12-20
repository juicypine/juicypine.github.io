-- 실습용 DB의 데이터 일관성 확인
SELECT COUNT(*) AS usage_total FROM usage_records;
SELECT COUNT(*) AS success_log_total FROM request_logs WHERE request_status='SUCCESS';
SELECT COUNT(*) AS budget_total FROM monthly_budgets;

-- 예산 행의 누적 사용량과 실제 성공 사용기록을 비교.
SELECT b.budget_id, u.email, b.calls_used,
       COUNT(r.usage_id) AS recorded_calls,
       b.spent_amount, COALESCE(SUM(r.cost_usd), 0) AS recorded_cost
FROM monthly_budgets b
JOIN app_users u ON u.user_id = b.user_id
LEFT JOIN usage_records r ON r.budget_id = b.budget_id
WHERE u.email LIKE 'perf_user_%@example.invalid'
GROUP BY b.budget_id, u.email, b.calls_used, b.spent_amount
ORDER BY u.email
LIMIT 10;
