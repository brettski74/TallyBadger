import { describe, expect, it } from "vitest";

import { addMoney, formatMoney, negateMoney } from "./loanLabels";

describe("formatMoney", () => {
  it("groups thousands from the decimal string, without float rounding", () => {
    expect(formatMoney("1234567.89")).toBe("1,234,567.89");
    expect(formatMoney("90071992547409.99")).toBe("90,071,992,547,409.99");
    expect(formatMoney("-639.81")).toBe("-639.81");
    expect(formatMoney("0.5")).toBe("0.50");
    expect(formatMoney("100")).toBe("100.00");
  });

  it("shows a dash for nothing and passes anything else through", () => {
    expect(formatMoney(null)).toBe("—");
    expect(formatMoney("")).toBe("—");
    expect(formatMoney("n/a")).toBe("n/a");
  });
});

describe("negateMoney", () => {
  it("flips the sign of a decimal string", () => {
    expect(negateMoney("-639.81")).toBe("639.81");
    expect(negateMoney("5000.00")).toBe("-5000.00");
    expect(negateMoney("0.00")).toBe("0.00");
  });
});

describe("addMoney", () => {
  it("adds decimal strings exactly", () => {
    expect(addMoney("0.10", "0.20")).toBe("0.30");
    expect(addMoney("493.86", "4935.10")).toBe("5428.96");
    expect(addMoney("0.00", "12")).toBe("12.00");
    expect(addMoney("-5.50", "2.25")).toBe("-3.25");
  });
});
