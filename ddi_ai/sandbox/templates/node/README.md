# Write a slugify function in Node.js

## Task

Implement `slugify(text)` in `slugify.js`:

- lowercase the text,
- replace every run of characters that are not `a-z` or `0-9` with one `-`,
- remove `-` from the start and end.

`slugify('Hello, World!')` returns `'hello-world'`.

Run the tests with `npm test` (or `node --test`), then press "Check my work".

## Hints

1. `text.toLowerCase()` lowercases a string.
2. `.replace(/[^a-z0-9]+/g, '-')` replaces runs of other characters.
3. `.replace(/^-+|-+$/g, '')` trims dashes at both ends.
