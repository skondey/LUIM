"""Learning records: progress, streaks, search and notifications (design Part E).

Modules (luim-rebrand-and-custom-branding):

- ``progress``: pure Course_Progress, Learning_Days, Learning_Streak, the ISO-week day count and
  the milestone bar fill, plus ``resolve_zone`` (an empty or unknown IANA zone means UTC).
- ``search``: pure course search (NFC + ``casefold()`` contiguous substring of the title or
  ``program_name``, My learning first, each group by title, each course once, 50 results, a
  200 code-point query).
- ``notifications``: pure selection of the runs shown in the Notifications_Button panel
  (Req 20.5).
- ``catalog``: the My learning list, current lesson sets (``spec/course.json``, cached by
  ETag), card fields and course icons.
- ``store``: SQL and in-memory stores for completions, events, the Saved_List, goals and
  completion dates.
- ``service``: the Learning_Service (lesson completion, events, stats, ordering,
  Certificates, Saved_List, goals with the envelope-encrypted Milestone_Text).

The package imports nothing at load time, so each module can be imported on its own.
"""
