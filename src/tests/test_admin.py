"""관리자 입력값 검증 단위 테스트 (DB 접속 불필요)."""
import unittest
from decimal import Decimal
from admin_service import clean_name, parse_price


class AdminValidatorTests(unittest.TestCase):
    def test_service_name_trim(self):
        self.assertEqual(clean_name('  Demo AI  '), 'Demo AI')

    def test_empty_service_name_rejected(self):
        with self.assertRaises(ValueError):
            clean_name('   ')

    def test_valid_price_exact_decimal(self):
        self.assertEqual(parse_price('0.12345678'), Decimal('0.12345678'))

    def test_invalid_prices_rejected(self):
        for value in ['-0.2', 'NaN', 'Infinity', '1.123456789', '9999999999999', 'hello']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_price(value)

    def test_zero_price_allowed(self):
        self.assertEqual(parse_price('0'), Decimal('0.00000000'))


if __name__ == '__main__':
    unittest.main()
