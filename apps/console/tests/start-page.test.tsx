import { render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import StartPage from "@/app/page";

afterEach(() => {
  vi.unstubAllGlobals();
});

test("the start page names the product and the console, and calls nothing", () => {
  const fetchSpy = vi.fn();
  vi.stubGlobal("fetch", fetchSpy);

  render(<StartPage />);

  expect(screen.getByRole("main")).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "Console" })).toBeInTheDocument();
  expect(screen.getByText("Harborline Support Agent")).toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(fetchSpy).not.toHaveBeenCalled();
});
