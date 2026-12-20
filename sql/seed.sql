-- 초기 테스트용 서비스 / 모델 / 가상 요금. 실제 사업자의 현재 요금이 아닙니다.
INSERT INTO ai_services(service_name)
VALUES ('OpenAI (Demo)'), ('Google (Demo)'), ('Anthropic (Demo)')
ON CONFLICT (service_name) DO NOTHING;

INSERT INTO ai_models(service_id, model_name)
SELECT s.service_id, v.model_name
FROM (VALUES
    ('OpenAI (Demo)', 'Model-A'),
    ('OpenAI (Demo)', 'Model-B'),
    ('Google (Demo)', 'Model-C'),
    ('Anthropic (Demo)', 'Model-D')
) AS v(service_name, model_name)
JOIN ai_services s ON s.service_name = v.service_name
ON CONFLICT (service_id, model_name) DO NOTHING;

INSERT INTO model_pricing(model_id, input_per_1m, output_per_1m)
SELECT m.model_id, v.input_price, v.output_price
FROM (VALUES
    ('Model-A', 1.00000000::NUMERIC, 4.00000000::NUMERIC),
    ('Model-B', 2.00000000::NUMERIC, 8.00000000::NUMERIC),
    ('Model-C', 0.50000000::NUMERIC, 2.00000000::NUMERIC),
    ('Model-D', 3.00000000::NUMERIC, 12.00000000::NUMERIC)
) AS v(model_name, input_price, output_price)
JOIN ai_models m ON m.model_name = v.model_name
WHERE NOT EXISTS (
    SELECT 1 FROM model_pricing p
    WHERE p.model_id = m.model_id AND p.valid_to IS NULL
);
