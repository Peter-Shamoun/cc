/** Showcase prompts preloaded by `/demo=<n>` (n = 1..20; 0 is the same as 1). Text must match the recordings exactly:
 * replay matches on it (normalised: case, spacing, dashes, quotes and trailing punctuation don't matter).
 * Prompts 1-3 are one conversation: open /demo=1, then send 2 and 3 in the same chat. */
export const DEMO_PROMPTS: readonly string[] = [
  "Show me claim 83542698, including the 837 submission, billed amount, paid amount, adjustments, payer, and payment status",
  "Show me claim 83542698, including the 837 submission, billed amount, paid amount, adjustments, payer, and payment status",
  "Why did UnitedHealthcare pay $0 on claim 83542698 when $1,581.97 was billed? Break down the adjustments and patient responsibility by line",
  "What are the recommended next best actions for claim 83542698?",
  "Show me the top 10 denied or unpaid Humana claims by billed amount for payments from July 1 to September 30, 2026, with the denial reason.",
  "What are the top 10 denial reasons by count and dollar amount across all payers?",
  "How have denial rates changed month over month from July to September 2026",
  "Which CPT codes are repeatedly denied by Humana, and what CARC/RARC patterns explain them? Plot the distribution.",
  "Identify recurring denials related to missing information, invalid modifiers, duplicate claims, or coding issues across all claims.",
  "Compare the median paid amount per unit for CPT 80053, 80061, and 82306 across UnitedHealthcare, Aetna, and Humana. Plot with a stacked bar chart by payer.",
  "Which CPT codes generate the highest payments for July-September 2026?",
  "Which payers have reduced their average payment per claim between July and September 2026? Plot the trend for the top 5.",
  "Find payers with unusually large differences in observed payments for comparable claims in September 2026.",
  "Show billed charges, remitted payments, adjustments, and denied amounts by payment month from April to September 2026, with a chart.",
  "What is the average and median time from claim submission to first remittance by payer, for July-September 2026 submissions?",
  "Find high-dollar denied or underpaid claims from July to September 2026 that may warrant review or appeal, excluding capitation.",
  "Show PLB adjustments, recoupments, and offsets in the 835 data by payer and reason code, and their impact on net remittance.",
  "Identify significant changes in payer denial patterns or payment behavior between July and September 2026.",
  "Rank appeal candidates from Q3 2026 by dollar value and denial reason.",
  "Which denial clusters should our revenue cycle team investigate first, and why? Weigh dollars, volume, and trend. Plot the denial amounts that could be appealed per cluster.",
  "Going into Q4 2026, run a trend analysis to summarize the five biggest revenue leakage risks and recovery opportunities our revenue cycle team should tackle. Plot the projected revenue gains.",
];

/** The prompt for a `/demo=<n>` path, or undefined for any other path. */
export function demoPromptForPath(pathname: string, base = '/'): string | undefined {
  const b = base.endsWith('/') ? base : `${base}/`;
  const match = pathname.startsWith(b) ? /^demo=(\d+)\/?$/.exec(pathname.slice(b.length)) : null;
  return match ? DEMO_PROMPTS[Number(match[1])] : undefined;
}
