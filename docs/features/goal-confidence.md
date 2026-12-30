# Goal Confidence Score (GCS)

Issue: ISS-036.

## Definition

GCS is the probability, from 1 to 99%, of finishing the main race within the goal time. An assessor
that is separate from the coach calculates it from stored evidence. No language model takes part.
The coach may quote and explain the result but cannot change it.

## Method

1. **Corrected Garmin prediction.** For each half or full marathon in the last two years, compare the
   result with the watch prediction from the week before. The mean ratio of the latest two races at the
   goal distance corrects today's prediction. An uncorrected prediction is not used.
2. **Runalyze prognosis.** Used as it is, with a 7% spread, until enough races allow a correction.
3. **Combination.** Forecasts are weighted by accuracy. Disagreement between them widens the result.
4. **Spread.** Taken from the errors the same method made on past races, at least 5%.
5. **Probability.** Student t with 4 degrees of freedom on relative time, because evidence is scarce.

Long runs, weekly volume and HRV are listed as conditions. They do not change the score, because
their effect in minutes is not proven for this athlete.

## Backtest

Each forecast uses only what was known before the race.

| Marathon | Forecast | Result | Error |
|----------|----------|--------|-------|
| 2025-12-07 | 4:45 | 4:39 | -2% |
| 2026-01-11 | 4:43 | 4:29 | -5% |
| 2026-12-06 | 4:50 | 5:04 | +5% |

The raw Garmin prediction was 18 to 28% too fast for the same races. Three races are few, so the
range shown to the athlete stays wide.

## Behaviour

- `/gcs` and questions in chat return the score, the 50% and 80% times, evidence and conditions.
- Run reports carry one line written by code. A score the model writes is removed.
- Evidence refreshes with the Garmin sync. A goal change is scored immediately from stored evidence.
- Without a goal time only the forecast is shown. Distances other than half and full are not scored.
- Scores from the old rubric are no longer shown in charts or given to the coach.

## Structure

| File | Responsibility |
|------|----------------|
| `app/agents/coach/goal_confidence.py` | Pure model |
| `app/agents/coach/goal_assessor.py` | Evidence, assessment and text |
| `app/core/goal_store.py` | Race results, predictions and daily scores |
