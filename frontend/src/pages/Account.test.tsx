import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { I18nProvider } from "../i18n/I18nProvider";
import Account, { initials } from "./Account";

const signOut = vi.fn();

const mockAuthUser = vi.hoisted(() => ({
  current: {
    user_id: 7,
    email: "alex.moreau@example.com",
    display_name: "Alex Moreau",
    role: "friend",
    is_admin: false,
    divers: [] as unknown[],
    features: undefined as { calendar?: boolean } | undefined,
  },
}));

vi.mock("../contexts/AuthContext", () => ({
  useAuth: () => ({
    user: mockAuthUser.current,
    checking: false,
    refresh: vi.fn(),
    signOut,
  }),
}));

function renderAccount(initial = "/account") {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={[initial]}>
        <Routes>
          <Route path="/account" element={<Account />} />
          <Route path="/login" element={<p>Login page</p>} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>
  );
}

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  mockAuthUser.current = {
    user_id: 7,
    email: "alex.moreau@example.com",
    display_name: "Alex Moreau",
    role: "friend",
    is_admin: false,
    divers: [] as unknown[],
    features: undefined,
  };
  // fetch is undefined in jsdom unless stubbed per-test
});

describe("initials", () => {
  it("uses first and last name parts", () => {
    expect(initials("Alex Moreau")).toBe("AM");
  });
  it("trims surrounding whitespace", () => {
    expect(initials("  Alex   Moreau  ")).toBe("AM");
  });
  it("handles single names", () => {
    expect(initials("Madonna")).toBe("MA");
  });
  it("falls back to the email local part", () => {
    expect(initials("", "alex.moreau@example.com")).toBe("AL");
  });
});

describe("Account (final V2)", () => {
  it("shows identity and switches sections via the sidebar", () => {    renderAccount();
    expect(screen.getByText("Alex Moreau")).toBeInTheDocument();
    expect(screen.getByText("alex.moreau@example.com")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    expect(screen.getByLabelText(/current password/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    expect(screen.getByRole("switch", { name: "New videos" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Profile" }));
    expect(screen.getByRole("link", { name: "View profile" })).toBeInTheDocument();
  });

  /**
   * Password-manager contract: while the user is authenticated the app must
   * render no password inputs except the deliberate change-password form of
   * the security section — and those must never read as a login to the
   * Bitwarden extension (documented `data-bwignore` exclusion + correct
   * autocomplete attributes).
   */
  it("keeps password inputs out of the DOM outside the security section", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/users/me/diver-score") {
        return new Response(JSON.stringify({ score: 0, provisional: true }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    renderAccount();
    // Default section (profile): a typical authenticated page shows no
    // password fields, so password managers have nothing to capture here.
    expect(document.querySelectorAll('input[type="password"]')).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    const fields = document.querySelectorAll('input[type="password"]');
    expect(fields).toHaveLength(3);
    for (const field of fields) {
      expect(field).toHaveAttribute("data-bwignore", "true");
    }
    expect(screen.getByLabelText(/current password/i)).toHaveAttribute("autocomplete", "current-password");
    expect(screen.getByLabelText(/^new password/i)).toHaveAttribute("autocomplete", "new-password");
    expect(screen.getByLabelText(/confirm new password/i)).toHaveAttribute("autocomplete", "new-password");
  });

  it("rejects mismatched passwords without calling the API", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "old-password-1" } });
    fireEvent.change(screen.getByLabelText(/^new password/i), { target: { value: "new-password-123" } });
    fireEvent.change(screen.getByLabelText(/confirm new password/i), { target: { value: "different-12345" } });
    fireEvent.click(screen.getByRole("button", { name: /change password/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("New passwords do not match");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("rejects short passwords without calling the API", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "old-password-1" } });
    fireEvent.change(screen.getByLabelText(/^new password/i), { target: { value: "short" } });
    fireEvent.change(screen.getByLabelText(/confirm new password/i), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: /change password/i }));
    expect(screen.getByRole("alert")).toHaveTextContent("at least 10 characters");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("changes the password and clears the form on success", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 200 }));
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "old-password-1" } });
    fireEvent.change(screen.getByLabelText(/^new password/i), { target: { value: "brand-new-password" } });
    fireEvent.change(screen.getByLabelText(/confirm new password/i), { target: { value: "brand-new-password" } });
    fireEvent.click(screen.getByRole("button", { name: /^change password/i }));
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent("Password changed")
    );
    expect(screen.getByLabelText(/current password/i)).toHaveValue("");
  });

  it("reports a wrong current password on 401", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 401 }));
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Security" }));
    fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: "wrong-password" } });
    fireEvent.change(screen.getByLabelText(/^new password/i), { target: { value: "brand-new-password" } });
    fireEvent.change(screen.getByLabelText(/confirm new password/i), { target: { value: "brand-new-password" } });
    fireEvent.click(screen.getByRole("button", { name: /^change password/i }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("Current password is incorrect")
    );
  });

  it("omits unbacked local-only email and digest switches", () => {
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    expect(screen.queryByRole("switch", { name: "Email notifications" })).toBeNull();
    expect(screen.queryByRole("switch", { name: "Weekly digest" })).toBeNull();
  });

  it("loads server alert toggles and persists them via PUT", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, init });
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          prefs: {
            new_video: true,
            video_ready: true,
            new_comment: true,
            comment_reply: true,
            milestone: true,
            sync_error: true,
            guest_activity: false,
          },
        }),
        { status: 200 },
      );
    });
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const guest = await screen.findByRole("switch", { name: "Guest activity" });
    expect(guest).toHaveAttribute("aria-checked", "false");
    fireEvent.click(guest);
    await waitFor(() => expect(guest).toHaveAttribute("aria-checked", "true"));
    const put = calls.find(call => call.init?.method === "PUT");
    expect(put?.url).toBe("/api/v1/notification-prefs");
    expect(JSON.parse(put?.init?.body as string)).toEqual({ type: "guest_activity", enabled: true });
  });

  it("shows calendar alert toggles only when the calendar feature is on", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, init });
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      return new Response(JSON.stringify({ prefs: { calendar_change: true, calendar_group_reminder: false } }), {
        status: 200,
      });
    });
    const first = renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    await screen.findByRole("switch", { name: "Guest activity" });
    expect(screen.queryByRole("switch", { name: "Reminder for every group session" })).toBeNull();
    first.unmount();
    mockAuthUser.current = { ...mockAuthUser.current, features: { calendar: true } };
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const group = await screen.findByRole("switch", { name: "Reminder for every group session" });
    await waitFor(() => expect(group).not.toBeDisabled());
    expect(group).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("switch", { name: "Changes and cancellations" })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(group);
    await waitFor(() => expect(group).toHaveAttribute("aria-checked", "true"));
    const put = calls.find(call => call.init?.method === "PUT");
    expect(JSON.parse(put?.init?.body as string)).toEqual({ type: "calendar_group_reminder", enabled: true });
  });

  it("disables server toggles until the initial GET resolves", async () => {
    let resolveGet!: (value: Response) => void;
    const getPromise = new Promise<Response>(resolve => {
      resolveGet = resolve;
    });
    const puts: RequestInit[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        puts.push(init);
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      // Each endpoint returns its own body. A Response can only be read once.
      if (url === "/api/v1/notification-prefs") return getPromise;
      return Response.json({ enabled: true });
    });
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    // Server toggles render from the fallback cache but stay disabled
    // while the initial GET is in flight — an early PUT could otherwise
    // be overwritten by the stale GET response.
    const guest = await screen.findByRole("switch", { name: "Guest activity" });
    const newVideo = screen.getByRole("switch", { name: "New videos" });
    expect(guest).toBeDisabled();
    expect(newVideo).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent(/loading/i);
    expect(puts).toHaveLength(0);
    resolveGet(
      new Response(
        JSON.stringify({
          prefs: {
            new_video: true,
            video_ready: true,
            new_comment: true,
            comment_reply: true,
            milestone: true,
            sync_error: true,
            guest_activity: false,
          },
        }),
        { status: 200 },
      ),
    );
    await waitFor(() => expect(guest).toBeEnabled());
    expect(newVideo).toBeEnabled();
  });

  it("falls back to the legacy milestone toggle when the API is down", async () => {
    localStorage.setItem("dive-analyser.prefs.v1", JSON.stringify({ milestoneAlerts: false }));
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("down"));
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const milestones = await screen.findByRole("switch", { name: "Milestones" });
    expect(milestones).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("alert")).toHaveTextContent(/last known values/i);
    expect(milestones).toBeDisabled();
  });

  it("pushes legacy milestoneAlerts=false to the server once on first sync", async () => {
    localStorage.setItem("dive-analyser.prefs.v1", JSON.stringify({ milestoneAlerts: false }));
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, init });
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          prefs: {
            new_video: true,
            video_ready: true,
            new_comment: true,
            comment_reply: true,
            milestone: true,
            sync_error: true,
            guest_activity: false,
          },
        }),
        { status: 200 },
      );
    });
    const first = renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const milestones = await screen.findByRole("switch", { name: "Milestones" });
    await waitFor(() => expect(milestones).toHaveAttribute("aria-checked", "false"));
    const puts = calls.filter(call => call.url === "/api/v1/notification-prefs" && call.init?.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(JSON.parse(puts[0].init?.body as string)).toEqual({ type: "milestone", enabled: false });
    expect(JSON.parse(localStorage.getItem("dive-analyser.prefs.v1") ?? "{}")).toMatchObject({
      milestoneMigrated: true,
    });
    first.unmount();
    calls.length = 0;
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    await screen.findByRole("switch", { name: "Milestones" });
    // Let the GET settle, then a tick for any spurious migration PUT.
    await waitFor(() => expect(calls.length).toBeGreaterThan(0));
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(
      calls.filter(call => call.url === "/api/v1/notification-prefs" && call.init?.method === "PUT"),
    ).toHaveLength(0);
  });

  it("skips the legacy migration when the server already has an explicit milestone override", async () => {
    localStorage.setItem("dive-analyser.prefs.v1", JSON.stringify({ milestoneAlerts: true }));
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, init });
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          prefs: {
            new_video: true,
            video_ready: true,
            new_comment: true,
            comment_reply: true,
            milestone: false,
            sync_error: true,
            guest_activity: false,
          },
          explicit: ["milestone"],
        }),
        { status: 200 },
      );
    });
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const milestones = await screen.findByRole("switch", { name: "Milestones" });
    // Server explicit false wins over legacy true: no PUT, server value shown.
    await waitFor(() => expect(milestones).toHaveAttribute("aria-checked", "false"));
    await waitFor(() => expect(calls.length).toBeGreaterThan(0));
    await new Promise(resolve => setTimeout(resolve, 50));
    expect(
      calls.filter(call => call.url === "/api/v1/notification-prefs" && call.init?.method === "PUT"),
    ).toHaveLength(0);
    expect(JSON.parse(localStorage.getItem("dive-analyser.prefs.v1") ?? "{}")).toMatchObject({
      milestoneMigrated: true,
    });
  });

  it("migrates legacy milestoneAlerts=false when the server has no explicit override", async () => {
    localStorage.setItem("dive-analyser.prefs.v1", JSON.stringify({ milestoneAlerts: false }));
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push({ url, init });
      if (url === "/api/v1/notification-prefs" && init?.method === "PUT") {
        const body = JSON.parse(init.body as string);
        return new Response(JSON.stringify({ type: body.type, enabled: body.enabled }), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          prefs: {
            new_video: true,
            video_ready: true,
            new_comment: true,
            comment_reply: true,
            milestone: true,
            sync_error: true,
            guest_activity: false,
          },
          explicit: [],
        }),
        { status: 200 },
      );
    });
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    const milestones = await screen.findByRole("switch", { name: "Milestones" });
    await waitFor(() => expect(milestones).toHaveAttribute("aria-checked", "false"));
    const puts = calls.filter(call => call.url === "/api/v1/notification-prefs" && call.init?.method === "PUT");
    expect(puts).toHaveLength(1);
    expect(JSON.parse(puts[0].init?.body as string)).toEqual({ type: "milestone", enabled: false });
    expect(JSON.parse(localStorage.getItem("dive-analyser.prefs.v1") ?? "{}")).toMatchObject({
      milestoneMigrated: true,
    });
  });

  it("does not show user A's cached prefs to user B when the API is down", async () => {
    // User A (id 7) cached a distinctive value; the stale pre-scoping
    // global key must also be ignored — it may hold another account's data.
    localStorage.setItem("dive-analyser.notif-prefs.server.v1:7", JSON.stringify({ new_video: false }));
    localStorage.setItem("dive-analyser.notif-prefs.server.v1", JSON.stringify({ new_video: false }));
    mockAuthUser.current = {
      ...mockAuthUser.current,
      user_id: 9,
      email: "bob@example.com",
      display_name: "Bob",
    };
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("down"));
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Notifications" }));
    // Server default for new_video is true; user A's cached false must not leak.
    const newVideo = await screen.findByRole("switch", { name: "New videos" });
    expect(newVideo).toHaveAttribute("aria-checked", "true");
  });

  it("warns that opt-in never publishes history and toggles the global switch", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ enabled: false }), { status: 200 }),
    );
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: "Fediverse" }));
    expect(
      await screen.findByText(/nothing is published/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/only the poster and a caption/i)).toBeInTheDocument();
    expect(screen.getAllByText(/never paste a share link/i).length).toBeGreaterThan(0);
    const toggle = screen.getByRole("switch", { name: "Allow cross-posting my public dives" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(JSON.stringify({ enabled: true }), { status: 200 }),
    );
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
  });

  it("shows the account diver score on the profile section", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/v1/users/me/diver-score") {
        return new Response(
          JSON.stringify({
            score: 42,
            provisional: true,
            performance: { mean_score: 7.5, rating_count: 2, points: 18, weight: 60 },
            judging: { evaluated_dives: 1, points: 2.5, weight: 25 },
            community: { interactions: 1, points: 0.3, weight: 15 },
          }),
          { status: 200 },
        );
      }
      return new Response("{}", { status: 200 });
    });
    renderAccount();
    expect(await screen.findByText("Provisional")).toBeInTheDocument();
    expect(screen.getByText(/Performance 7\.5\/10 · 2 votes/)).toBeInTheDocument();
    expect(screen.getByText(/1 dives evaluated/)).toBeInTheDocument();
    expect(screen.getByText(/1 community interactions/)).toBeInTheDocument();
  });

  it("signs out and returns to login", async () => {
    signOut.mockResolvedValue(undefined);
    renderAccount();
    fireEvent.click(screen.getByRole("button", { name: /sign out/i }));
    expect(signOut).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: /sign out/i }));
    await waitFor(() => expect(signOut).toHaveBeenCalled());
    expect(await screen.findByText("Login page")).toBeInTheDocument();
  });
});

it('opens language directly and clears credentials when leaving Security', () => {
  renderAccount('/account?section=language')
  expect(screen.getByRole('radio', { name: 'Français' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Security' }))
  expect(screen.queryByRole('radio')).toBeNull()
  fireEvent.change(screen.getByLabelText(/current password/i), { target: { value: 'sample-password' } })
  fireEvent.click(screen.getByRole('button', { name: /Language/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Security' }))
  expect(screen.getByLabelText(/current password/i)).toHaveValue('')
})

it('keeps unavailable email settings read-only, then shows the saved value after retry', async () => {
  let offline = true
  vi.spyOn(globalThis, 'fetch').mockImplementation(async input => {
    if (String(input).endsWith('/email-pref')) {
      if (offline) throw new Error('offline')
      return Response.json({ enabled: false })
    }
    return Response.json({ prefs: {} })
  })
  renderAccount('/account?section=notifications')
  expect(await screen.findByText('Setting unavailable.')).toBeVisible()
  expect(screen.queryByRole('switch', { name: 'Batch emails' })).toBeNull()
  offline = false
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  const toggle = await screen.findByRole('switch', { name: 'Batch emails' })
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).toHaveAttribute('aria-checked', 'false')
})

it('prevents a sharing change until the server confirms the current preference', async () => {
  const fetcher = vi.spyOn(globalThis, 'fetch').mockRejectedValueOnce(new Error('offline'))
  renderAccount('/account?section=fediverse')
  await screen.findByRole('alert')
  const toggle = screen.getByRole('switch', { name: 'Allow cross-posting my public dives' })
  expect(toggle).toBeDisabled()
  fetcher.mockResolvedValueOnce(Response.json({ enabled: true }))
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  await waitFor(() => expect(toggle).toBeEnabled())
  expect(toggle).toHaveAttribute('aria-checked', 'true')
})
