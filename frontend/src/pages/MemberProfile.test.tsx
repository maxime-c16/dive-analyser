import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, Link } from "react-router-dom";
import { I18nProvider } from "../i18n/I18nProvider";
import Account from "./Account";
import MemberProfile from "./MemberProfile";

vi.mock("../contexts/AuthContext", () => ({
  useAuth: () => ({
    user: {
      user_id: 7,
      email: "alex.moreau@example.com",
      display_name: "Alex Moreau",
      role: "friend",
      is_admin: false,
      divers: [],
    },
    checking: false,
    refresh: vi.fn(),
    signOut: vi.fn(),
  }),
}));

const pageOne = {
  items: [
    {
      key: "comment:5:u9:12",
      kind: "comment",
      direction: "received",
      created_at: "2026-10-05T10:00:00Z",
      actor: { user_id: 9, guest_id: null, display_name: "Bob Marlin" },
      dive: { id: 5, dive_code: "103B", dive_number: null, height: "3m", dive_datetime: "2026-10-05T09:00:00Z", diver_name: "Alex" },
      comment: { id: 12, body: "Great entry!" },
    },
    {
      key: "dive_like:6:g3:0",
      kind: "dive_like",
      direction: "received",
      created_at: null,
      actor: { user_id: null, guest_id: 3, display_name: "Nemo" },
      dive: { id: 6, dive_code: "201C", dive_number: null, height: "5m", dive_datetime: "2026-10-04T09:00:00Z", diver_name: "Alex" },
      comment: null,
    },
  ],
  next_before: null,
};

function fetchJson(payload: unknown, ok = true, status = 200) {
  return Promise.resolve({
    ok,
    status,
    json: () => Promise.resolve(payload),
  } as Response)
}

function renderAt(path: string) {
  return render(
    <I18nProvider>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/account" element={<Account />} />
          <Route path="/users/:userId" element={<MemberProfile />} />
          <Route path="/dives" element={<p>Library</p>} />
        </Routes>
      </MemoryRouter>
    </I18nProvider>,
  );
}

describe("Account activity section", () => {
  beforeEach(() => {
    localStorage.clear();
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("lists received activity with profile and clip links", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/users/me/activity")) return fetchJson(pageOne);
      return fetchJson({}, false, 404);
    });
    const user = userEvent.setup();
    renderAt("/account");
    await user.click(screen.getByRole("button", { name: "Activity" }));
    await waitFor(() => expect(screen.getByText("Bob Marlin")).toBeInTheDocument());
    const profileLink = screen.getByRole("link", { name: "Bob Marlin" });
    expect(profileLink).toHaveAttribute("href", "/users/9");
    const guestName = screen.getByText("Nemo");
    expect(guestName.closest("a")).toBeNull();
    const clipLinks = screen.getAllByRole("link", { name: /103B/ });
    expect(clipLinks[0]).toHaveAttribute("href", "/dives?clip=5&scope=all");
    expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("/users/me/activity"), { credentials: "same-origin" });
  });

  it("switching to the Sent tab re-queries with the direction filter", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/users/me/activity")) return fetchJson({ items: [], next_before: null });
      return fetchJson({}, false, 404);
    });
    const user = userEvent.setup();
    renderAt("/account");
    await user.click(screen.getByRole("button", { name: "Activity" }));
    await waitFor(() => expect(screen.getByText(/No activity/)).toBeInTheDocument());
    await user.click(screen.getByRole("button", { name: "Sent" }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining("direction=sent"), { credentials: "same-origin" }),
    );
  });
});

describe("MemberProfile", () => {
  beforeEach(() => {
    localStorage.clear();
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const profile = {
    user_id: 9,
    display_name: "Bob Marlin",
    role: "diver",
    is_admin: false,
    is_self: false,
    joined_at: "2025-01-15T00:00:00Z",
    divers: [{ diver_id: 3, display_name: "Bob" }],
    handle: "bob_marlin", bio: "Diving together", avatar_url: null,
  };

  it("renders the member identity and their visible activity timeline", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.includes("/users/9/dives")) return fetchJson({ items: [], next_before: null });
      if (url.includes("/users/9/activity")) return fetchJson(pageOne);
      return fetchJson({}, false, 404);
    });
    renderAt("/users/9");
    await waitFor(() => expect(screen.getByRole("heading", { name: "Bob Marlin" })).toBeInTheDocument());
    expect(screen.getByText(/Diver: Bob/)).toBeInTheDocument();
    expect(screen.getByText(/Member since/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Message" })).toBeInTheDocument();
    expect(screen.queryByText("diver")).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("tab", { name: "Activity" }));
    expect(await screen.findByText("Great entry!")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /103B/ })[0]).toHaveAttribute("href", "/dives?clip=5&scope=all");
  });

  it("hides a diver label that only repeats the member name and shows a plain fallback tile", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson({ ...profile, display_name: "Sara", divers: [{ diver_id: 3, display_name: "SARA" }] });
      if (url.includes("/users/9/dives")) return fetchJson({ items: [{ id: 43, dive_code: "301C", height: "1m", dive_datetime: "2026-10-08T12:00:00Z", visibility: "public", poster_url: null }], next_before: null });
      return fetchJson({ items: [], next_before: null });
    });
    renderAt("/users/9");
    const tile = await screen.findByRole("button", { name: /301C/ });
    expect(tile).toHaveTextContent("301C");
    expect(screen.queryByText(/Diver:/)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /SARA/ })).not.toBeInTheDocument();
  });

  it("opens on the dive grid and links tiles to the existing player", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.includes("/users/9/dives")) return fetchJson({ items: [{ id: 42, dive_code: "105B", height: "3m", dive_datetime: "2026-10-08T12:00:00Z", visibility: "public", poster_url: "/poster.jpg" }], next_before: null });
      return fetchJson({ items: [], next_before: null });
    });
    const user = userEvent.setup();
    renderAt("/users/9");
    const tile = await screen.findByRole("button", { name: /105B/ });
    expect(screen.getByRole("tab", { name: "Dives" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText("@bob_marlin")).toBeInTheDocument();
    expect(screen.getByText("Diving together")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit profile" })).not.toBeInTheDocument();
    await user.click(tile);
    expect(await screen.findByText("Library")).toBeInTheDocument();
  });

  it("copies the profile link from Share profile", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      return fetchJson({ items: [], next_before: null });
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "share", { configurable: true, value: undefined });
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    renderAt("/users/9");
    await user.click(await screen.findByRole("button", { name: "Share profile" }));
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/users/9`);
    expect(await screen.findByRole("button", { name: "Link copied" })).toBeInTheDocument();
  });

  it("says so when the profile link cannot be copied", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      return fetchJson({ items: [], next_before: null });
    });
    Object.defineProperty(navigator, "share", { configurable: true, value: undefined });
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) } });
    renderAt("/users/9");
    await user.click(await screen.findByRole("button", { name: "Share profile" }));
    expect(await screen.findByRole("button", { name: "Could not share" })).toBeInTheDocument();
  });

  it("offers a retry when the codes cannot load, instead of a skeleton forever", async () => {
    let codesCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.includes("/users/9/codes")) {
        codesCalls += 1;
        return codesCalls === 1 ? fetchJson({}, false, 500) : fetchJson({ codes: [], totals: { attempt_count: 0, session_count: 0, first_attempt_at: null, last_attempt_at: null } });
      }
      return fetchJson({ items: [], next_before: null });
    });
    const user = userEvent.setup();
    renderAt("/users/9");
    await user.click(await screen.findByRole("tab", { name: "Codes" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load the codes.");
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(codesCalls).toBe(2);
  });

  it("moves between profile tabs with the arrow keys, like any tab list", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      return fetchJson({ items: [], next_before: null });
    });
    const user = userEvent.setup();
    renderAt("/users/9");
    const dives = await screen.findByRole("tab", { name: "Dives" });
    expect(screen.getByRole("tablist", { name: /./ })).toContainElement(dives);
    expect(dives).toHaveAttribute("tabindex", "0");
    expect(screen.getByRole("tab", { name: "Activity" })).toHaveAttribute("tabindex", "-1");
    dives.focus();
    await user.keyboard("{ArrowRight}");
    const next = screen.getAllByRole("tab")[1];
    expect(next).toHaveAttribute("aria-selected", "true");
    expect(next).toHaveFocus();
    expect(screen.getByRole("tabpanel")).toHaveAttribute("aria-labelledby", next.id);
    await user.keyboard("{End}");
    expect(screen.getByRole("tab", { name: "Badges" })).toHaveFocus();
  });

  it("opens the achievements tab from the toast link and lists what the member unlocked", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.endsWith("/users/9/achievements")) return fetchJson({ total: 17, unlocked: 1, items: [{ key: "first_comment", category: "community", unlocked_at: "2026-10-09T10:00:00Z" }] });
      return fetchJson({ items: [], next_before: null });
    });
    const user = userEvent.setup();
    renderAt("/users/9?tab=achievements");
    expect(await screen.findByText("First comment")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Badges" })).toHaveAttribute("aria-selected", "true");
    await user.click(screen.getByRole("tab", { name: "Dives" }));
    expect(screen.getByText("First comment")).not.toBeVisible();
  });

  it("switches to the achievements tab when a ?tab link is followed on the same profile", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.endsWith("/users/9/achievements")) return fetchJson({ total: 17, unlocked: 1, items: [{ key: "first_comment", category: "community", unlocked_at: "2026-10-09T10:00:00Z" }] });
      return fetchJson({ items: [], next_before: null });
    });
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={["/users/9"]}>
          <Link to="/users/9?tab=achievements">Go achievements</Link>
          <Routes><Route path="/users/:userId" element={<MemberProfile />} /></Routes>
        </MemoryRouter>
      </I18nProvider>,
    );
    await screen.findByRole("heading", { name: "Bob Marlin" });
    expect(screen.getByRole("tab", { name: "Dives" })).toHaveAttribute("aria-selected", "true");
    await userEvent.setup().click(screen.getByRole("link", { name: "Go achievements" }));
    expect(await screen.findByText("First comment")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Badges" })).toHaveAttribute("aria-selected", "true");
  });

  it("lets the owner edit their bio and keeps the form after a handle conflict", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input, options) => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson({ ...profile, is_self: true });
      if (url.endsWith("/me/profile")) return fetchJson({}, false, 409);
      return fetchJson({ items: [], next_before: null });
    });
    const user = userEvent.setup();
    renderAt("/users/9");
    await user.click(await screen.findByRole("button", { name: "Edit profile" }));
    await user.clear(screen.getByRole("textbox", { name: "Bio" }));
    await user.type(screen.getByRole("textbox", { name: "Bio" }), "New bio");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already taken");
    expect(screen.getByRole("textbox", { name: "Bio" })).toHaveValue("New bio");
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/users/me/profile", expect.objectContaining({ method: "PUT", body: JSON.stringify({ display_name: "Bob Marlin", handle: "bob_marlin", bio: "New bio" }) }));
  });

  it("opens the editor from the Account link, for the owner only", async () => {
    let isSelf = true;
    vi.spyOn(globalThis, "fetch").mockImplementation(input =>
      String(input).endsWith("/users/9") ? fetchJson({ ...profile, is_self: isSelf }) : fetchJson({ items: [], next_before: null }));
    const { unmount } = renderAt("/users/9?edit=1");
    expect(await screen.findByRole("textbox", { name: "Bio" })).toBeInTheDocument();
    unmount();
    isSelf = false;
    renderAt("/users/9?edit=1");
    await screen.findByRole("heading", { name: "Bob Marlin" });
    expect(screen.queryByRole("textbox", { name: "Bio" })).not.toBeInTheDocument();
  });

  it("shows a recoverable error instead of loading forever", async () => {
    let profileCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(input => {
      if (!String(input).endsWith("/users/9")) return fetchJson({ items: [], next_before: null });
      return ++profileCalls === 1 ? fetchJson({}, false, 500) : fetchJson(profile);
    });
    renderAt("/users/9");
    await screen.findByRole("alert");
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("heading", { name: "Bob Marlin" })).toBeInTheDocument();
  });

  it("shows the not-found state for an unknown member", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (String(input).endsWith("/users/9")) return fetchJson(profile);
      if (url.includes("/users/9/dives")) return fetchJson({ items: [], next_before: null });
      if (url.includes("/users/9/activity")) return fetchJson(pageOne);
      return fetchJson({ detail: "User not found" }, false, 404);
    });
    renderAt("/users/999");
    await waitFor(() => expect(screen.getByText("Member not found")).toBeInTheDocument());
  });

  it("recovers from a not-found profile when navigating to a valid one", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/users/9")) return fetchJson(profile);
      if (url.includes("/users/9/dives")) return fetchJson({ items: [], next_before: null });
      if (url.includes("/users/9/activity")) return fetchJson(pageOne);
      return fetchJson({ detail: "User not found" }, false, 404);
    });
    const user = userEvent.setup();
    render(
      <I18nProvider>
        <MemoryRouter initialEntries={["/users/999"]}>
          <Routes>
            <Route path="/users/:userId" element={<MemberProfile />} />
          </Routes>
          <Link to="/users/9">goto valid profile</Link>
        </MemoryRouter>
      </I18nProvider>,
    );
    await waitFor(() => expect(screen.getByText("Member not found")).toBeInTheDocument());
    await user.click(screen.getByText("goto valid profile"));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Bob Marlin" })).toBeInTheDocument());
  });
});
