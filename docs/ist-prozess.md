# Ist-Prozess Bestellung bis Zahlung (manuell)

Notation: BPMN 2.0 · Schlauchservice Baumann GmbH und Lieferant

## Beteiligte

| Pool | Rolle |
|---|---|
| Lieferant (z. B. Festo, Heizmann, SFS, Schwarz Stahl, Forrer, mcc) | bestätigt, liefert, verrechnet |
| Schlauchservice Baumann | bestellt, prüft Wareneingang (Lager), prüft und bezahlt Rechnung |

## Ablauf Lieferant

| ID | Typ | Beschriftung | Weiter zu |
|---|---|---|---|
| L1 | Start (Nachricht) | Bestellung eingegangen | L2 |
| L2 | Aufgabe | Auftrag bestätigen (AB senden) | L3 |
| L3 | Aufgabe | Ware + Lieferschein liefern | G1 |
| G1 | XOR | Rechnungsart je Lieferant? | Einzel: L4a / Sammel: L4b |
| L4a | Aufgabe | Einzelrechnung pro Bestellung senden | G2 |
| L4b | Aufgabe | Sammelrechnung Ende Monat senden | G2 |
| G2 | XOR (Zusammenführung) | – | L5 |
| L5 | Ende (Nachricht) | Rechnung versendet | – |

## Ablauf Schlauchservice

| ID | Typ | Beschriftung | Weiter zu |
|---|---|---|---|
| S1 | Start | Bestellbedarf | S2 |
| S2 | Aufgabe (System) | Bestellung automatisch erstellen | S3 |
| S3 | Zwischenereignis (Nachricht, wartend) | Auftragsbestätigung erhalten | S4 |
| S4 | Zwischenereignis (Nachricht, wartend) | Lieferung erhalten | S5 |
| S5 | Aufgabe (Lager) | **Ware mit Auftragsbestätigung abgleichen** | S6 |
| S6 | Zwischenereignis (Nachricht, wartend) | Rechnung erhalten | S7 |
| S7 | Aufgabe | Rechnung abgleichen | S8 |
| S8 | Aufgabe | Rechnung bezahlen | E1 |
| E1 | Ende | Rechnung bezahlt | – |

Assoziation an S5: *Lieferschein liegt der Ware bei, wird danach nicht weiter verwendet.*

## Nachrichtenflüsse

| Von | Nach | Inhalt |
|---|---|---|
| S2 | L1 | Bestellung |
| L2 | S3 | Auftragsbestätigung |
| L3 | S4 | Ware + Lieferschein |
| L5 | S6 | Rechnung |

## Schmerzpunkte

1. Rechnungsabgleich (S7) von Hand, bei Sammelrechnungen mit bis zu ca. 40 Bestellungen pro Rechnung
2. Jeder Lieferant hat ein eigenes Layout, eigene Einheiten und Preiseinheiten
3. Nebenkosten (Porto, Fracht, Verpackung, Zuschläge) erscheinen oft erst auf AB oder Rechnung
4. Teillieferungen und offene Restmengen sind nur im Kopf bzw. auf Papier nachvollziehbar
5. Der Lieferschein wird nach dem Wareneingang nicht mehr genutzt

## Ansatzpunkte telos

- Kern: S7 (Extraktion + regelbasierter Abgleich Rechnung ↔ AB ↔ Bestellung)
- Physischer Wareneingang (S5) bleibt beim Lager, ausserhalb des Systems
- Lieferschein optional: falls als PDF vorhanden, Abgleich verrechnete ↔ gelieferte Menge
