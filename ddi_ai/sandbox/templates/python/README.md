# Write a word counter in Python

## Task

Open `word_count.py` and implement `word_count(text)` so it returns a
dictionary mapping each word to how often it appears.

- Words are compared in lowercase (`"Hi"` and `"hi"` are the same word).
- The punctuation marks `. , ! ?` are ignored.
- An empty text returns `{}`.

Run the tests with `python3 -m unittest -v`, then press "Check my work".

## Hints

1. `text.lower().split()` gives you the words.
2. `word.strip(".,!?")` removes punctuation around a word.
3. `collections.Counter` counts things for you; `dict(counter)` turns it into a dict.
