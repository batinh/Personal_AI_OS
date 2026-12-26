# Dynamic race coach

Extends [the adaptive endurance coach](adaptive-endurance-coach.md). Issue: ISS-031.

## Problem

The target race lived in one config field that chat could not change. Once it passed, every
flow reported "Race Week" for five months. Write tools were hidden behind a keyword list, so
"Cập nhật plan" reached the model without a way to save. The model still answered "đã lưu".

## Behaviour

- The athlete adds, changes or removes races and goal times by chatting. The nearest A race is
  the target; B and C races are context. When the target passes, the next race takes over.
  With no race left, the coach moves to recovery and then maintenance.
- `rebuild_weekly_plan` reshapes the remaining days of a week around what the athlete says.
  Completed and past days are never rewritten. The Sunday job keeps days arranged in chat.
- Volume is guidance from the weeks really run, tapering from recent peak volume. The model may
  deviate and must explain why. Illness, pain and injury are the only hard stops.
- Workout names such as `W13D6` mean the athlete follows another plan, which the coach supports.
- "💾 Đã lưu" is added by code from successful writes. Text the model writes there is removed.

## Structure

| File | Responsibility |
|------|----------------|
| `app/core/races.py` | Pure race calendar functions over `config["races"]` |
| `app/agents/coach/planning_tools.py` | Chat tools: `save_race`, `remove_race`, `rebuild_weekly_plan` |
| `app/agents/coach/volume.py` | Pure weekly volume guidance |
| `app/agents/coach/receipts.py` | Receipts for changes the database confirmed |

`load_config()` applies the rollover, so every flow reads the same target race.
The top-level `race_*` fields remain, so the console and `/setup` keep working.

## Not included

Undo and plan revisions remain open in ISS-028.
