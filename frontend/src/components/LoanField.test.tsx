import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { helpLastTabOrder } from "../lib/helpLastTabOrder";
import { LoanField } from "./LoanField";

function field() {
  render(
    <form onKeyDown={helpLastTabOrder({ wrap: true })}>
      <LoanField label="Start date" help="Required. The date the opening balance is as of.">
        {(control) => <input {...control} type="date" />}
      </LoanField>
    </form>,
  );
  return { button: screen.getByRole("button", { name: "About Start date" }), tip: () => screen.getByRole("tooltip", { hidden: true }) };
}

describe("LoanField help", () => {
  afterEach(() => vi.restoreAllMocks());

  it("describes the control whether or not the explanation is showing", () => {
    field();
    expect(screen.getByLabelText("Start date")).toHaveAccessibleDescription(
      "Required. The date the opening balance is as of.",
    );
  });

  it("shows the explanation on hover and hides it when the pointer leaves", async () => {
    const user = userEvent.setup();
    const { button, tip } = field();
    expect(tip()).not.toBeVisible();
    await user.hover(button);
    expect(tip()).toBeVisible();
    await user.unhover(button);
    expect(tip()).not.toBeVisible();
  });

  it("shows the explanation on keyboard focus and hides it on Escape", async () => {
    const user = userEvent.setup();
    const { tip } = field();
    await user.tab(); // the field
    await user.tab(); // then its help
    expect(screen.getByRole("button", { name: "About Start date" })).toHaveFocus();
    expect(tip()).toBeVisible();
    await user.keyboard("{Escape}");
    expect(tip()).not.toBeVisible();
  });

  it("positions the explanation against the window, not the dialog, so a scrolling dialog can't clip it", async () => {
    const user = userEvent.setup();
    const { button, tip } = field();
    vi.spyOn(button, "getBoundingClientRect").mockReturnValue(
      { top: 100, bottom: 116, left: 40, right: 56, width: 16, height: 16, x: 40, y: 100, toJSON: () => ({}) },
    );
    await user.hover(button);
    expect(tip()).toHaveStyle({ position: "fixed", top: "122px", left: "40px" });
  });

  it("keeps the explanation inside the window near its right edge", async () => {
    const user = userEvent.setup();
    const { button, tip } = field();
    vi.spyOn(button, "getBoundingClientRect").mockReturnValue(
      { top: 100, bottom: 116, left: window.innerWidth - 20, right: window.innerWidth - 4, width: 16, height: 16,
        x: window.innerWidth - 20, y: 100, toJSON: () => ({}) },
    );
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(300);
    await user.hover(button);
    expect(tip()).toHaveStyle({ left: `${window.innerWidth - 300 - 8}px` });
  });

  it("closes when anything scrolls", async () => {
    const user = userEvent.setup();
    const { button, tip } = field();
    await user.hover(button);
    fireEvent.scroll(document);
    expect(tip()).not.toBeVisible();
  });
});

describe("Tab order with field help", () => {
  function form(wrap: boolean) {
    render(
      <>
        <form aria-label="Terms" onKeyDown={helpLastTabOrder({ wrap })}>
          <LoanField label="Rate" help="Required.">{(c) => <input {...c} />}</LoanField>
          <LoanField label="Payment" help="Optional.">{(c) => <input {...c} />}</LoanField>
          <details>
            <summary>Advanced</summary>
            <LoanField label="Grace" help="Warnings only.">{(c) => <input {...c} />}</LoanField>
          </details>
          <button type="button" disabled>Disabled</button>
          <button type="submit">Save</button>
        </form>
        <button type="button">After</button>
      </>,
    );
  }

  const names = async (user: ReturnType<typeof userEvent.setup>, presses: number, shift = false) => {
    const seen: string[] = [];
    for (let i = 0; i < presses; i++) {
      await user.keyboard(shift ? "{Shift>}{Tab}{/Shift}" : "{Tab}");
      const el = document.activeElement as HTMLInputElement;
      seen.push(el.getAttribute("aria-label") ?? (el.labels?.[0]?.textContent || el.textContent || ""));
    }
    return seen;
  };

  it("tabs through the fields and buttons first, then their help, then wraps to the first field", async () => {
    const user = userEvent.setup();
    form(true);
    expect(await names(user, 7)).toEqual(["Rate", "Payment", "Advanced", "Save", "About Rate", "About Payment", "Rate"]);
    expect(await names(user, 2, true)).toEqual(["About Payment", "About Rate"]);
  });

  it("goes back from the first field to the last help when it wraps", async () => {
    const user = userEvent.setup();
    form(true);
    await user.tab();
    expect(await names(user, 1, true)).toEqual(["About Payment"]);
  });

  it("includes the fields and help of an open Advanced section in display order", async () => {
    const user = userEvent.setup();
    form(true);
    await user.click(screen.getByText("Advanced"));
    screen.getByText("Advanced").focus();
    expect(await names(user, 6)).toEqual(["Grace", "Save", "About Rate", "About Payment", "About Grace", "Rate"]);
  });

  it("moves on past the container after the last help when it doesn't wrap", async () => {
    const user = userEvent.setup();
    form(false);
    expect(await names(user, 7)).toEqual(["Rate", "Payment", "Advanced", "Save", "About Rate", "About Payment", "After"]);
  });
});
