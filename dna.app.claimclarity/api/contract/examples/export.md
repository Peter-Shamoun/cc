# Paid amount by payer

_Exported from ClaimClarity on 2026-10-25T20:00:00Z._

## Question

Paid amount by payer

## Answer

Paid amount by payer.

**SQL**

```sql
SELECT payer_name, SUM(paid_amount) AS paid_amount, COUNT(*) AS claims
FROM gold.claim_837
GROUP BY 1
ORDER BY paid_amount DESC
```

**Result**

| Payer name | Paid amount | Claims |
| --- | --- | --- |
| BCBS | 42257.08 | 184 |
| Humana | 36120.80 | 166 |
| Aetna | 35374.61 | 177 |
| Cigna | 35081.47 | 174 |
| UnitedHealthcare | 34768.43 | 171 |
| Medicare | 34713.01 | 160 |
| Medicaid | 32699.00 | 168 |

_Chart: Bar chart of paid amount by payer, 7 points._

**Sources**

- Claims (`gold.claim_837`)
