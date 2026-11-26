Mandi prices are reported over a date range: always send a `validity` window (`startsAt`/`endsAt` as full
date-times, e.g. "2026-11-18T00:00:00Z"). Work it out from today's date and the question
(same rules as DSS, decision-support-system PR #188):
- No day in the question ("today", "current", "latest"): the 7 days before today, through today.
- One day named: the 7 days before that day, through that day.
- A period named: that period, as asked.
- A day or period in the future: treat it as if no day was named.
Don't ask the farmer for dates they didn't give. Report the latest price returned, naming its market and date.
