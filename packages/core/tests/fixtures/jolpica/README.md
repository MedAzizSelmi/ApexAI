# Jolpica response fixtures

Real recorded responses from the Jolpica F1 API (Ergast-compatible format), used to test
the Jolpica adapter without network access.

| File | Original fixture | Contents |
|---|---|---|
| `races_2023.json` | `races/2023@races.json` | Full 2023 schedule (22 rounds, 6 sprint weekends) |
| `results_2023_r9.json` | `results/2023@9@results.json` | 2023 Austrian GP race results |
| `qualifying_2023_r13.json` | `qualifying/2023@13@qualifying.json` | 2023 Dutch GP qualifying |
| `sprint_2023_page1.json` | `sprint/2023@sprint.json` | First page of 2023 sprint results (round 4 complete, round 9 split) |

Synthetic (written for this project in the exact Ergast format, not recorded):

| File | Contents |
|---|---|
| `driverstandings_2023.json` | Standings after round 9 using the drivers of `results_2023_r9.json`; includes an excluded driver with no position (`positionText` "D", as Schumacher 1997) and a malformed row (no points). Totals are illustrative, not the real 2023 figures. |
| `constructorstandings_2023.json` | Constructor standings after round 9 (illustrative totals). |

Notable real-world quirks these recordings contain (and the tests cover):

- Sprint weekends label the Sprint Shootout as `SecondPractice` (legacy Ergast format).
- Row-based pagination splits one race's results across pages.
- `permanentNumber` reflects a driver's *current* number, not the one used at the time.

Source: [jolpica/jolpica-f1](https://github.com/jolpica/jolpica-f1), `tests/fixtures/ergast_responses`,
commit `4b904aa`. Copyright the jolpica-f1 contributors, licensed under the
[Apache License 2.0](https://github.com/jolpica/jolpica-f1/blob/main/LICENSE).
The underlying F1 data is subject to the Jolpica terms of use.
