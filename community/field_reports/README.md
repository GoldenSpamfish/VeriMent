# Community Field Reports

Veriment is in **Early Alpha**. This folder collects **sanitized, distilled session findings** from hardware builds, fab-house DFM comparisons, and multiphysics bench correlations submitted as Pull Requests.

## Submitting a Field Report PR
1. Copy [`../../templates/field_report.md`](../../templates/field_report.md) to `community/field_reports/YYYY-MM-DD_<area>_<slug>.md` (or ask your coding agent to generate it automatically from your session).
2. Strip all proprietary CAD models, Gerbers, company/client names, and raw chat transcripts.
3. Open a PR to [`https://github.com/GoldenSpamfish/VeriMent`](https://github.com/GoldenSpamfish/VeriMent).

Maintainers promote validated findings and synthetic regression tests into core solvers and checklists via [`PROMOTION_QUEUE.md`](../../PROMOTION_QUEUE.md).
