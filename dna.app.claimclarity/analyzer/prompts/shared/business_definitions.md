Business definitions (gold tables):
- Every gold row is one EDI event; nothing is merged or netted. A claim (one patient control number) can have several 837 claims (original, replacement, void) and several 835 claim payments (payment, denial, reversal, correction, secondary payer).
- denied: an 835 claim payment with clp02_claim_status = '4' unless the question defines it otherwise.
- short-paid: a payment below what was expected for the claim. Denials, reversals and $0 payments are not short-pays. List claims by patient control number, one row each.
- The 835 claim payment and its lines and adjustments carry the payer name and payment date of their payment; the 837 claim and its lines carry the payer billed and the submission date.
- 277 statuses and HL7 messages are their own gold tables. A 277 status names its claim by patient control number; an HL7 message shares no identifier with any 835, 837 or 277 row.
- Time basis matters: payment date (bpr16_effective_date), service date (dtm472_service_date in 835 tables, dtp472_service_date in 837 tables) and submission date (bht04_date) give different answers; use the one the question names.
- Never answer about another customer: the session can only see the logged-in customer's data. Data is read-only.
- The data starts with the lab's first delivered file. Claims billed before that appear only through their 835s, so "first submission" and "billed lines" refer to what is in the data.
