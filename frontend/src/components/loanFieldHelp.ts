// What each Loan form field means, shared by the New Loan and Edit terms forms. Each starts by
// saying whether it is required, optional and changes the calculation, or for information only.

export const LOAN_FIELD_HELP = {
  name: "Required. A name for this Loan, e.g. the property and the term.",
  lender: "Required. The party you owe: the bank or other lender.",
  liability_account:
    "Required. The liability account the Loan's balance lives in. It belongs to this Loan alone over the Loan's " +
    "dates; payments are posted to it as ordinary journal entries.",
  interest_account: "Required. The expense account Interest charges are posted to. Several Loans can share one.",
  start_date:
    "Required. The date the opening balance is as of; interest is counted from here. For a new mortgage, the " +
    "advance date; for a renewal or an existing mortgage, the date of the lender's balance. Renewal documents " +
    "are often dated a day after the date their interest runs from: if the balance after the first payment " +
    "doesn't match the lender's, try the day before.",
  opening_balance:
    "Required. What is owed on the start date: the amount advanced for a new mortgage, or the lender's balance " +
    "for a renewal or an existing mortgage.",
  maturity_date: "Required. The last day of this term, when the Loan is renewed or paid out.",
  amortization_months:
    "Required. The months left at the start date to repay the whole balance, e.g. 324 for a renewal with 27 " +
    "years to go. The standard payment is worked out from it.",
  payment_frequency: "Required. How often regular payments are due.",
  first_payment_date:
    "Required. The first regular payment after the start date; later ones follow from it. A day the month " +
    "doesn't have falls on its last day.",
  second_payment_day: "Required for semi-monthly payments. The day of the month of the second payment.",
  annual_rate: "Required. The nominal annual interest rate as the lender quotes it, e.g. 3.99.",
  payment:
    "Optional; changes the calculation. The regular payment. Filled in with the standard payment (rounded up " +
    "to the cent) once the terms are complete, and worked out again as you change them. Type the lender's " +
    "figure to keep it instead; clear it to go back to the standard payment.",
  opening_payment:
    "Required. The regular payment from the start date, as the lender set it. Later payment changes are " +
    "recorded as Loan changes.",
  first_payment_balance:
    "Optional; only checks the calculation, not saved. The lender's balance right after the first payment, " +
    "e.g. from a statement. The preview compares its own figure with it and suggests a start date or odd-days " +
    "method that would match.",
  advance_date: "Optional; for your information only. When the money was first lent.",
  original_principal: "Optional; for your information only. The amount first lent.",
  interest_adjustment:
    "Optional; changes the calculation. For a new mortgage only: the interest from the advance up to one " +
    "payment period before the first payment, charged on its own as an interest adjustment, either paid " +
    "separately or deducted from the advance. Choose None for a renewal or an existing balance.",
  compounding:
    "Optional; changes the calculation. How often the quoted rate compounds. Canadian fixed-rate mortgages " +
    "compound semi-annually (the default).",
  odd_days_method:
    "Optional; changes the calculation. How interest is charged for an interval that isn't exactly one " +
    "payment period, such as a partial first period or one with a lump sum. Simple: the effective annual " +
    "rate x days / 365. Compound: the effective annual rate compounded over the days. Lenders differ; the " +
    "balance after first payment check shows which one yours uses.",
  rate_change_policy:
    "Optional; changes the calculation for variable rates. When a rate change is recorded without a new " +
    "payment: hold the payment, or recalculate it to keep the remaining amortization.",
  grace_days:
    "Optional; warnings only. A payment within this many days either side of a scheduled date counts as that " +
    "payment, and a missed payment is only flagged once this many days have passed.",
} as const;
