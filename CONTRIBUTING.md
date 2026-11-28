# Contributing

## Code conventions

- **English only** in code: names, comments, docstrings, error messages, commit messages.
- **No logic in the entry point.** `main` / CLI only parses input, calls the pipeline
  and prints the result. All domain logic lives in `extraction/` or `rules/`.
- **Money and weights use `Decimal`**, never `float`.
- **Warnings and errors carry codes**, not sentences (e.g. `ARTICLE_NOT_FOUND`).
  Translation into German/English happens only at output (i18n).

## Glossary (German domain term → code)

| German | Code |
|---|---|
| Bestellung | `PurchaseOrder` |
| Bestellnummer | `order_number` |
| Auftragsbestätigung (AB) | `OrderConfirmation` |
| Änderungs-AB | `is_change` |
| Rechnung | `Invoice` |
| Sammelrechnung | collective invoice (`Invoice.is_collective`) |
| Lieferblock | `DeliveryBlock` |
| Lieferschein / -nummer | `DeliveryNote` / `delivery_note_number` |
| Lieferant / Lieferantennummer | `Supplier` / `supplier_number` |
| Kundennummer (beim Lieferanten) | `customer_number` |
| Position / «Ihre Position» | `position` / `order_position` |
| Lieferanten-Artikelnummer | `supplier_article_number` |
| Eigene Artikelnummer | `own_article_number` |
| Menge / Einheit | `quantity` / `unit` |
| Preiseinheit (z.B. /100 Stk) | `price_unit` |
| Rabatt | `discount_percent` (Zeile) / `LineType.DISCOUNT` (Rabattzeile) |
| Nebenkosten (Porto, Fracht, Verpackung, Zuschlag) | `LineType.CHARGE` |
| Nettobetrag / Nettototal | `net_amount` / `net_total` |
| MwSt | `vat_rate` / `vat_amount` |
| Fehler / Hinweis | `Severity.ERROR` / `Severity.NOTICE` |
| Befund | `Finding` |

## Git workflow

1. `git checkout main && git pull`
2. `git checkout -b feature/<topic>`
3. Commit, then `git push -u origin feature/<topic>`
4. Open a pull request – the other person reviews before merging into `main`.

Never commit real supplier documents (`data/private/`, `*.xlsx`).
