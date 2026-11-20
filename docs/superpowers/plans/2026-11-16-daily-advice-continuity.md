# Daily Advice Continuity Implementation Plan

**Goal:** Keep each stock's same-day recommendations consistent with earlier advice and user-reported position changes; show estimated sale P&L without inventing executions.

**Architecture:** A persistent `DailyAdviceStore` prepares notification text and commits a plan only after notification submission succeeds. Structured intraday decision metadata enters the shared notification gateway; other advice for that stock is presented as a review of the existing plan. Successful position edits reconcile quantity feedback, not broker trades.

**Tech Stack:** Python 3.9+, standard-library JSON/Decimal/threading, existing unittest and macOS notification adapter.

**Spec:** User-approved design in this chat, November 16, 2026.

## Constraints
- Preserve existing uncommitted work; do not create branches, commit, restart the app, or alter real holdings.
- No notification means no assumed fill. A holding edit confirms only user-reported net quantity; costs and prices are not fabricated as trades.
- No repeat sell of an already reported quantity. Partial execution does not imply automatic execution of the balance.
- New observations cannot silently cancel an earlier decision or issue an opposite instruction.
- Estimates use reference cost and live quote, explicitly excluding sale fees; missing inputs produce “暂缺”, not zero.
- Same-day plans survive restart, but are not reused as executable advice on a new trading day.

## Task 1: Persistent plan and P&L policy
- [x] Add `tests/test_daily_advice.py`: 1200→800 complete, 1200→1000 partial, unchanged/cost-only unknown, increase/opposite side, next day, restart, failed notification, price/cost missing, 400×(21.09−30.595)=−3802.
- [x] Run `python3 -m unittest discover -s tests -p 'test_daily_advice.py' -v` and confirm missing behavior.
- [x] Add `daily_advice.py` with `DailyAdviceStore.prepare`, `commit`, `reconcile_position`, and `sale_estimate`.
- [x] Run the tests again and inspect exact notification text.

## Task 2: Wire notification and holdings feedback
- [x] Add integration tests using a temporary plan store and the real `StockMenuBar` notification wrapper with mocked OS delivery only.
- [x] Add structured advice metadata to `IntradaySignal` and confirmed policy outcomes.
- [x] Wrap `_notify` centrally; only persist a submitted proposal, suppress unchanged repeat decisions, and preserve unassociated notifications.
- [x] Reconcile position updates only after successful save, including batch edits and trade-ledger synchronization. Cost-only updates do not count as executions; removing monitoring does not mean liquidation.
- [x] Test original 14:15 sell→14:27 duplicate→14:37 observation and edits of 200/400 shares.

## Task 3: Verification and documentation
- [x] Run focused policy, notification, position-edit and ledger suites; then the full unittest suite.
- [x] Inspect changed lines, syntax, whitespace, and state-file failure handling.
- [x] Document estimated versus realized P&L and net-position limitations in the usage guide; report restart requirement without restarting automatically.

## Verification results
- 45 new advice-policy/integration tests pass; 314 focused regression tests pass.
- Full suite: 1591 tests, one unrelated date-sensitive error and one skip. `test_screen_results_restore_limit_up_snapshot` uses an October 26 fixture that expires against the November 16 clock; it passes when its clock is pinned to its fixture date. No unrelated test or freshness behavior was changed.
- Syntax and whitespace checks pass. Review found five edge cases, all fixed with regression tests: final capped quantity, silent pause persistence, partial-feedback pause preservation, durable pre-delivery reservation, and transient position-update race recovery. A second review confirmed these findings closed.
- No app restart, real position edit, trade creation, branch, or commit performed.
