# Knowledge_Base

The Platform Assistant answers only from this directory, the Plan configuration and
the legal documents (Req 25.1). Content is operator-supplied: the repository ships
no entries. This README is not an entry and is never indexed. Production startup
refuses to run with the Assistant enabled until at least one `*.md` entry exists here.

## Entry format

One entry per `*.md` file in this directory (sub-directories are not read). Each
file starts with YAML front matter, then the entry text:

```markdown
---
id: getting-started
title: Getting started
route: /programs/new
---
Entry text in markdown.
```

| Key     | Required | Rules |
|---------|----------|-------|
| `id`    | yes | 1-64 lower-case letters, digits, `.`, `_` or `-`, starting with a letter or digit. Unique across files. This is the id the Assistant cites as a source. |
| `title` | yes | 1-200 characters, not blank. |
| `route` | no  | In-app path starting with a single `/`, for example `/pricing` or `/voice`. No scheme or host. |

No other keys are allowed. The body below the closing `---` must not be blank.

An invalid file is left out of the Knowledge_Base and logged with the file name and
every reason (missing front matter, invalid YAML, bad or duplicate id, missing title,
bad route, unknown key, empty body). Other entries are not affected; fix the file and
load the Knowledge_Base again.

## Generated entries

These are built from configuration. Do not write them by hand; ids containing `:` are reserved.

- `plan:<plan id>`: one per valid Plan in `billing.plans`, with name, price, currency,
  billing period and Credit amount exactly as configured. Rejected Plans get no entry.
- `legal:<type>`: one per `legal.documents` type (`terms`, `privacy`, `cookies`), for
  the version currently in effect.

Do not put prices or Credit amounts in markdown entries. The Assistant may only state
those values from the `plan:*` entries.

## Indexing

Entries are chunked and stored in the `documents` table with `source_type='kb'` and no
course (`course_id NULL`) through the existing RAG store. Re-indexing unchanged entries
is a no-op.
