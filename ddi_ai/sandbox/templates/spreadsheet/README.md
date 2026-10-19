# Summarise monthly expenses

`expenses.csv` lists January's expenses with a date, a category and an amount.

## Task

Create `summary.csv` with the total spent per category:

- header row `category,total`
- one row per category, sorted A to Z
- totals with two decimals, for example `Meals,88.50`

Use a spreadsheet (pivot table or SUMIF, then export as CSV) or any tool you
like in the terminal. Then press "Check my work".

## Hints

1. There are four categories: Meals, Office, Software, Travel.
2. In a spreadsheet: `=SUMIF(B:B, "Travel", C:C)`.
3. Check your numbers: the four totals add up to the sum of the `amount` column.
