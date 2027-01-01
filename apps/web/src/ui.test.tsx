import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { ApiError, fmt } from "./api";
import { ErrorBox, FixtureBadge, Status } from "./components/ui";

describe("honest status rendering", () => {
  it("shows unknown instead of success when status is missing", () => {
    render(<Status value={undefined} />);
    expect(screen.getByText("unknown")).toBeInTheDocument();
  });
  it("renders intervention_required as a failure badge", () => {
    render(<Status value="intervention_required" />);
    expect(screen.getByText("intervention required")).toHaveClass("badge-bad");
  });
  it("marks fixture outputs", () => {
    render(<FixtureBadge show />);
    expect(screen.getByText("FIXTURE")).toBeInTheDocument();
  });
  it("shows actionable validation details and retry hints", () => {
    const e = new ApiError(503, "BACKLOG_LIMIT", "Admission stopped", [{ path: "$.x", message: "bad" }], "req-1", 30);
    render(<ErrorBox error={e} />);
    expect(screen.getByRole("alert")).toHaveTextContent("BACKLOG_LIMIT");
    expect(screen.getByRole("alert")).toHaveTextContent("Retry after 30s");
    expect(screen.getByRole("alert")).toHaveTextContent("$.x");
  });
  it("formats missing numbers as a dash, not zero", () => {
    expect(fmt.pct(null)).toBe("—");
    expect(fmt.num(undefined)).toBe("—");
  });
});
