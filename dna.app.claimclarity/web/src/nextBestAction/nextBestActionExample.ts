interface ClaimLine {
  cpt: string;
  description: string;
  billed: number;
  allowed: number;
  paid: number;
  contractualAdjustment: number;
  patientResponsibility: number;
  adjustmentCodes: string;
  engineAction: string;
  routingQueue: string;
}

const EXAMPLE_CLAIM_ID = '000000';

const money = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
export const asMoney = (amount: number) => money.format(amount);

export const EXAMPLE_CLAIM = {
  claimId: EXAMPLE_CLAIM_ID,
  summary: [
    { label: 'Claim ID', value: EXAMPLE_CLAIM_ID }, { label: 'Patient', value: 'Jane Doe' },
    { label: 'Payer', value: 'Example Payer' },
    { label: 'Billed Amount', value: '$260.00' }, { label: 'Allowed Amount', value: '$65.00' },
    { label: 'Paid Amount', value: '$45.00' }, { label: 'Contractual (CO-45)', value: '$195.00' },
    { label: 'Patient Responsibility (PR-1)', value: '$20.00' },
  ],
  paymentHistory: [
    { event: '$10.00 paid', date: '2026-01-01' },
    { event: 'Reversed and repaid $45.00', date: '2026-02-01' },
  ],
  lines: [
    { cpt: '80050', description: 'General health panel', billed: 100, allowed: 25, paid: 25, contractualAdjustment: 75, patientResponsibility: 0, adjustmentCodes: 'CO-45', engineAction: 'no_action', routingQueue: 'resolved_queue' },
    { cpt: '80061', description: 'Lipid panel', billed: 50, allowed: 10, paid: 10, contractualAdjustment: 40, patientResponsibility: 0, adjustmentCodes: 'CO-45', engineAction: 'no_action', routingQueue: 'resolved_queue' },
    { cpt: '82306', description: 'Vitamin D, 25-hydroxy', billed: 80, allowed: 20, paid: 0, contractualAdjustment: 60, patientResponsibility: 20, adjustmentCodes: 'CO-45 · PR-1', engineAction: 'bill_patient', routingQueue: 'patient_billing_queue' },
    { cpt: '83036', description: 'Hemoglobin A1c', billed: 30, allowed: 10, paid: 10, contractualAdjustment: 20, patientResponsibility: 0, adjustmentCodes: 'CO-45', engineAction: 'no_action', routingQueue: 'resolved_queue' },
  ] satisfies ClaimLine[],
  recommendation: {
    actionName: 'Bill Patient',
    actionId: 'bill_patient',
    amount: 20,
    routingQueue: 'patient_billing_queue',
    engineReason: 'Adjustment is patient responsibility (deductible/coinsurance/copay). Remaining balance bills to the patient.',
    explanation: 'Example Payer paid this claim against its allowed amount: the $195.00 difference across the lines is contractual (CO-45) and is written off, not appealed. The one open balance is the $20.00 deductible (PR-1) on the Vitamin D line, which is above the $5.00 billing floor, so it bills to the patient. The other three lines need no action.',
    rulesFired: [
      { label: 'Line 82306', text: 'Adjustments are patient responsibility (PR-1) and the balance of $20.00 is at least the $5.00 minimum billable balance.', action: 'bill_patient' },
      { label: 'Lines 80050, 80061, 83036', text: 'Paid, with only a CO-45 contractual adjustment and no denial signal.', action: 'no_action' },
    ],
  },
};

export function namesExampleClaim(text: string): boolean {
  return (text.match(/\d{6,}/g) ?? [] as string[]).includes(EXAMPLE_CLAIM_ID);
}
