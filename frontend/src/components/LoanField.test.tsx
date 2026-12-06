import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { LoanField } from "./LoanField";

function field() {
  render(
    <LoanField label="Start date" help="Required. The date the opening balance is as of.">
      {(control) => <input {...control} type="date" />}
    </LoanField>,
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
    await user.tab();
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
