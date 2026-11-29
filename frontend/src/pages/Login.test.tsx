import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { I18nProvider } from "../i18n/I18nProvider";
import Login from "./Login";

/**
 * Password-manager regression tests (Bitwarden "save login" false positives):
 * the sign-in page must keep the fields password managers expect so they CAN
 * save/autofill at a genuine sign-in, and a successful sign-in must end the
 * document with a full navigation so the extension's captured credentials
 * cannot be re-offered on later in-app form submissions
 * (utils/documentNavigation.ts).
 */
const replaceDocument = vi.hoisted(() => vi.fn());
const refresh = vi.hoisted(() => vi.fn());

vi.mock("../utils/documentNavigation", () => ({ replaceDocument }));
vi.mock("../contexts/AuthContext", () => ({
  useAuth: () => ({
    user: null,
    checking: false,
    refresh,
    signOut: vi.fn(),
  }),
}));

function renderLogin(initial = "/login") {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={[initial]}>
        <Routes>
          <Route path="/login" element={<Login />} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  replaceDocument.mockClear();
  refresh.mockClear();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
    const url = String(input);
    if (url.includes("/auth/registration-status")) {
      return Response.json({ registration_enabled: false });
    }
    return new Response("{}", { status: 200 });
  });
});

describe("Login (password-manager contract)", () => {
  it("exposes username and password fields password managers can save and autofill", () => {
    renderLogin();
    const email = screen.getByPlaceholderText('you@example.com');
    expect(email).toHaveAttribute("autocomplete", "username");
    expect(email).toHaveAttribute("type", "email");
    const password = screen.getByPlaceholderText('••••••••');
    expect(password).toHaveAttribute("autocomplete", "current-password");
    expect(password).toHaveAttribute("type", "password");
    // The real login form is the ONE place credentials belong: it must not be
    // excluded from password managers.
    expect(password).not.toHaveAttribute("data-bwignore");
    expect(email).not.toHaveAttribute("data-bwignore");
  });

  it("ends a successful sign-in with a full document navigation to the requested page", async () => {
    renderLogin("/login?next=/dives");
    fireEvent.change(screen.getByPlaceholderText('you@example.com'), {
      target: { value: "alex@example.test" },
    });
    fireEvent.change(screen.getByPlaceholderText('••••••••'), {
      target: { value: "correct-horse-battery" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(replaceDocument).toHaveBeenCalledWith("/dives"));
    expect(refresh).toHaveBeenCalled();
    // Exactly one login POST with the submitted credentials.
    const posts = vi.mocked(globalThis.fetch).mock.calls.filter(
      ([input, init]) =>
        String(input).includes("/auth/login") && (init as RequestInit | undefined)?.method === "POST",
    );
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0][1]?.body))).toMatchObject({
      email: "alex@example.test",
      password: "correct-horse-battery",
    });
  });

  it("does not navigate away when the credentials are rejected", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/auth/registration-status")) {
        return Response.json({ registration_enabled: false });
      }
      return new Response("{}", { status: 401 });
    });
    renderLogin();
    fireEvent.change(screen.getByPlaceholderText('you@example.com'), {
      target: { value: "alex@example.test" },
    });
    fireEvent.change(screen.getByPlaceholderText('••••••••'), {
      target: { value: "wrong-password" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByText(/invalid/i)).toBeInTheDocument());
    expect(replaceDocument).not.toHaveBeenCalled();
    expect(refresh).not.toHaveBeenCalled();
  });
});
