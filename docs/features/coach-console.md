# Coach console

Extends [the dynamic race coach](dynamic-race-coach.md) and [Garmin Dyno](garmin-dyno.md). Issue: ISS-034.

## Principle

| Who | Owns | In the "Huấn luyện" tab |
|-----|------|-------------------------|
| Athlete | Races, goals, thresholds, habits | Editable |
| Watch | Plan, heart rate zones, recovery | Read-only, with sync and an on/off switch |
| System | One write path, visible conflicts | No separate copy of any setting |

Telegram stays the place to change the schedule. The console shows the result.

## Behaviour

- Races are edited in one place. Chat, `/setup` and the console all write `config["races"]`.
- Forms send the values they loaded with the values submitted. Only fields the user changed are
  saved. If a field also changed elsewhere, the newer value stays and the page names the conflict.
- Turning Garmin off stops every Garmin request. Stored data remains readable.
- Habits (usual weekly distance and training days) are context for the coach, not limits.
- The run report quotes the next three scheduled days, so it does not invent the next workout.

## Structure

| File | Responsibility |
|------|----------------|
| `app/routers/coach_console.py` | API under `/console/coach` |
| `app/core/form_merge.py` | Pure three-way merge of a form |
| `app/core/races.py` | Race validation and calendar |
| `templates/_coach_tab.html` | The tab |

`/admin` and `/console/setup/coaching` were removed because they wrote the old fields.
