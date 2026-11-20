import unittest
from unittest import mock

from stock_menubar import StockMenuBar, market_rebound_guidance
from turnover_tracker import Snapshot, Source


class MarketSummaryEnvironmentTests(unittest.TestCase):
    def test_rebound_guidance_avoids_absolute_deleveraging_language(self):
        guidance = market_rebound_guidance(-1.0)

        self.assertIn('收回支撑', guidance)
        self.assertIn('量能承接', guidance)
        self.assertIn('控制风险', guidance)
        self.assertNotIn('任何反弹都是减仓窗口', guidance)

    def test_rebound_guidance_keeps_strong_market_message(self):
        guidance = market_rebound_guidance(1.0)

        self.assertIn('量能继续配合', guidance)
        self.assertIn('避免追高', guidance)

    def test_summary_keeps_yi_units_and_divergence_conclusion(self):
        app = StockMenuBar.__new__(StockMenuBar)
        quote = dict(price=3200, high=3300, low=3150, open=3190,
                     prev_close=3190, change_pct=0.3, date='2026-10-13')
        app.stock_data = {code: dict(quote) for code in ('sh000001', 'sz399001', 'sz399006')}
        app.sector_data = {'_all': [{'name': '行业甲', 'change': 1.0}], 'top': [], 'bottom': []}
        app._limit_stocks = {}
        app._turnover_snapshot = Snapshot('10:30', 60, 9000, 8000, 18000, 22000, Source.LOCAL)
        app.turnover_tracker = mock.Mock()
        app.turnover_tracker.recent_full_day_turnovers.return_value = [16000, 17000]
        app.get_concept_summary_data = mock.Mock(return_value={'sectors': [], 'rising': 80, 'falling': 20})
        app.get_kline_data = mock.Mock(return_value=[])
        app._market_turnover_lines = mock.Mock(return_value=['全天预估22,000亿'])

        report = app.generate_market_summary()

        self.assertIn('全天预估：22,000亿', report)
        self.assertIn('环境判断：放量分歧', report)
        conclusion = next(line for line in report.splitlines() if line.startswith('📌 核心结论：'))
        self.assertIn('放量分歧', conclusion)

    def test_summary_includes_five_level_activity_and_dynamic_cycle_window(self):
        app = StockMenuBar.__new__(StockMenuBar)
        quote = dict(price=3200, high=3300, low=3150, open=3190,
                     prev_close=3190, change_pct=1.0, date='2026-10-15')
        app.stock_data = {code: dict(quote) for code in ('sh000001', 'sz399001', 'sz399006')}
        app.sector_data = {'_all': [{'name': '行业甲', 'change': 1.0}], 'top': [], 'bottom': []}
        app._limit_stocks = {}
        app._turnover_snapshot = Snapshot('14:30', 195, 25000, 22000, 24000, 27000, Source.LOCAL)
        app.turnover_tracker = mock.Mock()
        app.turnover_tracker.recent_full_day_turnovers.return_value = [21000, 22000, 23000, 24000, 25000]
        app.get_concept_summary_data = mock.Mock(return_value={'sectors': [], 'rising': 80, 'falling': 20})
        app.get_kline_data = mock.Mock(return_value=[])
        app._market_turnover_lines = mock.Mock(return_value=['全天预估27,000亿'])

        report = app.generate_market_summary()

        self.assertIn('量能活跃度=比较强', report)
        self.assertIn('上涨参考', report)
        self.assertIn('天数仅作风险窗口参考', report)


class MidnightTurnoverComparisonTests(unittest.TestCase):
    def test_after_midnight_uses_full_day_comparison(self):
        """零点后生成的复盘：today 已是上一交易日全天数，
        应做全天对比而不是误报「昨日同期数据暂缺」。"""
        app = StockMenuBar.__new__(StockMenuBar)
        app.market_turnover = {"today": 16088e8, "previous": 19550e8}
        app._turnover_snapshot = None
        app._trading_minutes_elapsed = lambda: 0  # 开盘前/零点后
        app._predict_daily_turnover = lambda current: (None, None)

        lines = app._market_turnover_lines()

        joined = "\n".join(lines)
        self.assertIn("市场总成交  16,088亿", joined)
        self.assertIn("较上一交易日全天", joined)
        self.assertNotIn("昨日同期数据暂缺", joined)

    def test_title_uses_quote_date_not_generation_date(self):
        """零点后生成：标题应为数据交易日（10.26），不是生成日（10.27）。"""
        app = StockMenuBar.__new__(StockMenuBar)
        quote = dict(price=3698, high=3710, low=3680, open=3690,
                     prev_close=3691, change_pct=0.19, date='2026-10-26')
        app.stock_data = {code: dict(quote) for code in ('sh000001', 'sz399001', 'sz399006')}
        app.sector_data = {'_all': [], 'top': [], 'bottom': []}
        app._limit_stocks = {}
        app._turnover_snapshot = None
        app.turnover_tracker = mock.Mock()
        app.turnover_tracker.recent_full_day_turnovers.return_value = []
        app.get_concept_summary_data = mock.Mock(return_value={'sectors': [], 'rising': 0, 'falling': 0})
        app.get_kline_data = mock.Mock(return_value=[])
        app._market_turnover_lines = mock.Mock(return_value=["市场总成交  16,088亿"])

        report = app.generate_market_summary()

        self.assertIn("📊 10.26 复盘", report)
        self.assertIn("数据日期 2026-10-26", report)
        self.assertNotIn("📊 10.27 复盘", report)
