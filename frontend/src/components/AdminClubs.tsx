import { useEffect, useRef, useState } from "react";
import {
  CalendarDays,
  CalendarCheck,
  CheckCircle2,
  ChevronLeft,
  Circle,
  ChevronRight,
  FileDown,
  Layers,
  Plus,
  RefreshCw,
  UserPlus,
  Users,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { useAuth } from "../contexts/AuthContext";
import {
  adminClubsApi as api,
  type Club,
  type ClubDetail,
  type ImportPreview,
  type Member,
} from "../services/adminClubsApi";
type ClubCandidate = { user_id: number; display_name: string; email: string };
import type { Role } from "../calendar/api";
import { keepFocusOnPress } from "../calendar/useStrings";
import MemberAvatar from "./MemberAvatar";
import { askConfirm } from "./workspace/confirm";
import ConfirmDialog from "./workspace/ConfirmDialog";
import SkeletonRows from "./workspace/SkeletonRows";
import Toast from "./workspace/Toast";
import WorkspaceTabs from "./workspace/WorkspaceTabs";
import "./AdminClubs.css";

const copy = {
  fr: {
    title: "Clubs",
    intro:
      "Préparez les clubs et leurs calendriers, même avant leur ouverture aux membres.",
    create: "Créer un club",
    name: "Nom du club",
    slug: "Identifiant",
    short: "Nom court",
    timezone: "Fuseau horaire",
    selfJoin: "Permettre aux nouveaux inscrits de sélectionner ce club",
    selfJoinNote:
      "La sélection accorde immédiatement une affiliation déclarée, sans vérification.",
    save: "Enregistrer",
    cancel: "Annuler",
    loading: "Chargement…",
    refresh: "Actualiser",
    back: "Tous les clubs",
    empty:
      "Aucun club. Créez le premier club pour préparer ses membres et ses groupes.",
    selectPage: "Sélectionner cette page",
    selected: "sélectionnés",
    selectedOne: "1 sélectionné",
    clearSelection: "Vider la sélection",
    bulkGroup: "Affecter un groupe",
    bulkRole: "Changer le rôle",
    bulkRemove: "Retirer du club",
    applySelection: "Appliquer à la sélection",
    bulkConfirm: "Appliquer cette action à ces membres ?",
    editMember: "Modifier",
    selectAccount: "Sélectionner les résultats",
    attachAccounts: "Rattacher les comptes",
    searchHint:
      "20 résultats maximum par recherche ; affinez le nom pour retrouver un autre compte.",
    members: "Membres",
    groups: "Groupes",
    imports: "Imports",
    launch: "Ouverture",
    memberNote:
      "Comptes de l’application uniquement. Un responsable gère le club ; un coach dispose des autorisations choisies ci-dessous.",
    addMember: "Rattacher un compte existant",
    search: "Rechercher un nom ou un email",
    choose: "Choisir un compte",
    role: "Rôle",
    member: "Membre",
    coach: "Coach",
    manager: "Responsable",
    add: "Ajouter",
    next: "Page suivante",
    previous: "Page précédente",
    none: "Non affecté",
    group: "Groupe",
    from: "À partir du",
    assign: "Affecter",
    publish: "Publier des événements",
    assignGrant: "Affecter les groupes",
    remove: "Retirer du club",
    removeShort: "Retirer",
    removeConfirm: "Retirer ce membre du club ? Son historique sera conservé.",
    groupsNote:
      "Les membres voient les entraînements du groupe qui leur est affecté. Les coachs voient les deux groupes.",
    createGroup: "Créer un groupe",
    groupName: "Nom du groupe",
    noGroups:
      "Créez les groupes avant de répartir les membres et d’importer les séances.",
    bundles: "Sources préparées",
    noBundles:
      "Aucune source préparée sur le serveur. Les documents privés doivent être déposés une fois par un opérateur ; ils ne sont jamais publiés dans la bibliothèque.",
    importNote:
      "Prévisualisez les changements avant de les appliquer. Les compétitions importées restent en brouillon. Les séances sont publiées dans leur groupe et seront visibles à l’ouverture du calendrier.",
    season: "Début de saison",
    beginners: "Groupe de la source débutants",
    advanced: "Groupe de la source confirmés",
    preview: "Prévisualiser",
    apply: "Appliquer cet import",
    drafts: "Compétitions en brouillon",
    resources: "Nouvelles ressources",
    sourceLinks: "Nouvelles références de sources",
    alertProblem:
      "Le traitement des alertes nécessite une vérification sur le serveur.",
    created: "À créer",
    updated: "À modifier",
    unchanged: "Inchangées",
    conflicts: "Conflits",
    missing: "Absentes de la source",
    review: "Séances à créer ou modifier",
    date: "Date et heure",
    venue: "Lieu",
    action: "Action",
    conflictNote:
      "Les conflits et les séances absentes ne sont pas écrasés ni annulés automatiquement.",
    confirmImport:
      "J’ai vérifié les dates, les horaires, les lieux et les groupes de cette prévisualisation.",
    noChanges: "Aucune séance à créer ou modifier.",
    applied:
      "Import appliqué. Prévisualisez à nouveau pour vérifier le résultat.",
    saved: "Modifications enregistrées.",
    done: "Fait",
    todo: "À faire",
    select: "Sélectionner",
    doneSelecting: "Terminer",
    off: "Calendrier fermé",
    on: "Calendrier ouvert",
    global:
      "Ce réglage ouvre ou ferme l’onglet Calendrier pour tous les utilisateurs connectés. Les droits des clubs et des groupes continuent de limiter les événements visibles.",
    preparation: "Avant l’ouverture",
    managers: "Responsable nommé",
    readyGroups: "Groupes créés",
    assigned: "Membres affectés",
    events: "Séances publiées",
    worker: "Envois automatiques vérifiés (2 passages)",
    operator:
      "Les envois automatiques s’installent sur le serveur. Le compteur ci-dessus constate leurs passages ; il ne prouve pas à lui seul que l’installation est faite.",
    sources_reviewed: "J’ai vérifié les sources et les événements du pilote.",
    roles_reviewed:
      "J’ai vérifié les responsables, coachs et groupes des membres.",
    device_tested:
      "J’ai testé le parcours sur iPhone, VoiceOver et l’export vers une application calendrier.",
    retention_reviewed:
      "Le stockage privé, la sauvegarde et la conservation des sources sont validés.",
    timer_verified:
      "L’installation du timer serveur et deux passages programmés sont vérifiés.",
    enable: "Ouvrir le calendrier",
    pause: "Fermer le calendrier",
    enableConfirm:
      "Ouvrir le calendrier à tous les utilisateurs connectés ? Les notifications pourront être traitées selon leurs préférences.",
    pauseConfirm:
      "Fermer le calendrier et suspendre les prochains traitements ? Les données seront conservées. Un envoi déjà en cours peut se terminer.",
    unavailable:
      "Impossible de charger les clubs. Vérifiez votre connexion et l’installation de la migration d’administration.",
    noResults: "Aucun compte trouvé.",
  },
  en: {
    title: "Clubs",
    intro: "Prepare clubs and their calendars before opening them to members.",
    create: "Create club",
    name: "Club name",
    slug: "Identifier",
    short: "Short name",
    timezone: "Time zone",
    selfJoin: "Let new accounts select this club",
    selfJoinNote:
      "Selecting the club immediately grants a self-declared membership, without verification.",
    save: "Save changes",
    cancel: "Cancel",
    loading: "Loading…",
    refresh: "Refresh",
    back: "All clubs",
    empty: "No clubs yet. Create a club to prepare its members and groups.",
    selectPage: "Select this page",
    selected: "selected",
    selectedOne: "1 selected",
    clearSelection: "Clear selection",
    bulkGroup: "Assign a group",
    bulkRole: "Change role",
    bulkRemove: "Remove from club",
    applySelection: "Apply to selection",
    bulkConfirm: "Apply this action to these members?",
    editMember: "Edit",
    selectAccount: "Select search results",
    attachAccounts: "Attach accounts",
    searchHint:
      "Up to 20 results per search; narrow the name to find another account.",
    members: "Members",
    groups: "Groups",
    imports: "Imports",
    launch: "Opening",
    memberNote:
      "App accounts only. Managers administer the club; coaches have the permissions selected below.",
    addMember: "Add an existing account",
    search: "Search name or email",
    choose: "Choose an account",
    role: "Role",
    member: "Member",
    coach: "Coach",
    manager: "Manager",
    add: "Add",
    next: "Next page",
    previous: "Previous page",
    none: "Unassigned",
    group: "Group",
    from: "Effective from",
    assign: "Assign",
    publish: "Publish events",
    assignGrant: "Assign groups",
    remove: "Remove from club",
    removeShort: "Remove",
    removeConfirm:
      "Remove this member from the club? Their history will be kept.",
    groupsNote:
      "Members see training for their assigned group. Coaches see both groups.",
    createGroup: "Create group",
    groupName: "Group name",
    noGroups: "Create groups before assigning members and importing sessions.",
    bundles: "Prepared sources",
    noBundles:
      "No prepared sources on the server. An operator must stage private documents once; they are never published in the video library.",
    importNote:
      "Preview changes before applying them. Imported competitions stay as drafts. Training sessions are published to their groups and become visible when the calendar opens.",
    season: "Season start",
    beginners: "Beginners source group",
    advanced: "Advanced source group",
    preview: "Preview",
    apply: "Apply this import",
    drafts: "Draft competitions",
    resources: "New resources",
    sourceLinks: "New source references",
    alertProblem: "The alerts worker needs a server check.",
    created: "To create",
    updated: "To update",
    unchanged: "Unchanged",
    conflicts: "Conflicts",
    missing: "Missing from source",
    review: "Sessions to create or update",
    date: "Date and time",
    venue: "Venue",
    action: "Action",
    conflictNote:
      "Conflicts and missing sessions are never automatically overwritten or cancelled.",
    confirmImport:
      "I have checked the dates, times, venues and groups in this preview.",
    noChanges: "No sessions to create or update.",
    applied: "Import applied. Preview again to verify the result.",
    saved: "Changes saved.",
    done: "Done",
    todo: "To do",
    select: "Select",
    doneSelecting: "Done",
    off: "Calendar closed",
    on: "Calendar open",
    global:
      "This setting opens or closes the Calendar tab for all signed-in users. Club and group permissions still restrict which events they can see.",
    preparation: "Before opening",
    managers: "Manager appointed",
    readyGroups: "Groups created",
    assigned: "Members assigned",
    events: "Published sessions",
    worker: "Automatic sends checked (2 runs)",
    operator:
      "Automatic sends are installed on the server. The counter above observes their runs; it does not by itself prove the installation is done.",
    sources_reviewed: "I have reviewed the pilot sources and events.",
    roles_reviewed: "I have reviewed managers, coaches and member groups.",
    device_tested:
      "I have tested iPhone, VoiceOver and export to a calendar app.",
    retention_reviewed:
      "Private storage, backups and source retention are approved.",
    timer_verified:
      "The server timer installation and two scheduled runs are verified.",
    enable: "Open calendar",
    pause: "Close calendar",
    enableConfirm:
      "Open the calendar to all signed-in users? Notifications may be processed according to their preferences.",
    pauseConfirm:
      "Close the calendar and pause subsequent processing? Data will be kept. A send already in progress may finish.",
    unavailable:
      "Unable to load clubs. Check your connection and the club administration migration.",
    noResults: "No accounts found.",
  },
};
type Copy = typeof copy.en;
const picked = (t: Copy, n: number) => (n === 1 ? t.selectedOne : `${n} ${t.selected}`);
type Run = (fn: () => Promise<unknown>, message?: string) => Promise<boolean>;
const sections = ["members", "groups", "imports", "launch"] as const;
export type ClubSection = (typeof sections)[number];
const sectionIcons = { members: Users, groups: Layers, imports: FileDown, launch: CalendarCheck };
/** Where the club screen is, when the page keeps it in its URL. */
export type ClubRoute = {
  club: number | null;
  part: string | null;
  open: (club: number | null) => void;
  setPart: (part: ClubSection) => void;
};
const checksInitial = {
  sources_reviewed: false,
  roles_reviewed: false,
  device_tested: false,
  retention_reviewed: false,
  timer_verified: false,
};
const slugify = (value: string) =>
  value
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")
    .slice(0, 64);

export default function AdminClubs({ route, onName }: { route?: ClubRoute; onName?: (name: string | null) => void }) {
  const { i18n } = useTranslation();
  const t = copy[i18n.resolvedLanguage?.startsWith("fr") ? "fr" : "en"];
  const { refresh: refreshAuth } = useAuth();
  const [clubs, setClubs] = useState<Club[]>([]);
  const [clubCursor, setClubCursor] = useState<number | null>(null);
  // Without a route (rendered on its own) the open club lives in state.
  const [ownClub, setOwnClub] = useState<number | null>(null);
  const [ownPart, setOwnPart] = useState<ClubSection>("members");
  const selected = route ? route.club : ownClub;
  const section: ClubSection =
    sections.find((key) => key === (route ? route.part : ownPart)) ?? "members";
  const open = route ? route.open : setOwnClub;
  const setSection = route ? route.setPart : setOwnPart;
  const [detail, setDetail] = useState<ClubDetail | null>(null);
  const [cursors, setCursors] = useState([0]);
  const [creating, setCreating] = useState(false);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const lock = useRef(false);
  const cursor = cursors[cursors.length - 1];
  useEffect(() => {
    setDetail(null);
    setCursors([0]);
  }, [selected]);
  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    const load =
      selected === null
        ? api.list().then((data) => {
            if (live) {
              setClubs(data.items);
              setClubCursor(data.next_cursor);
            }
          })
        : api.detail(selected, cursor).then((data) => {
            if (live) setDetail(data);
          });
    load
      .catch(() => {
        if (live) setError(t.unavailable);
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [selected, cursor, revision, t.unavailable]);
  const run: Run = async (fn, message = t.saved) => {
    if (lock.current) return false;
    lock.current = true;
    setBusy(true);
    setError(null);
    try {
      await fn();
      setNotice(message);
      if (message) setRevision((v) => v + 1);
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : t.unavailable);
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  };
  const shown = selected !== null && detail?.club.id === selected ? detail : null;
  const shownName = shown?.club.name ?? null;
  useEffect(() => {
    onName?.(shownName);
    return () => onName?.(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shownName]);
  return (
    <section className="admin-clubs" aria-label={t.title}>
      {selected !== null && !onName && (
        <button
          type="button"
          className="ws-link clubs-back"
          disabled={busy}
          onClick={() => open(null)}
        >
          <ChevronLeft size={18} aria-hidden />
          {t.back}
        </button>
      )}
      {/* An open club is named by the page title; its refresh sits beside the tabs. */}
      {!(selected !== null && onName) && (
      <div className={`admin-head${selected === null ? " is-repeat" : onName ? " is-titled" : ""}`}>
        <div>
          <h2>{selected === null ? t.title : shown?.club.name ?? "\u00a0"}</h2>
          {selected === null && <p className="ws-lede">{t.intro}</p>}
          {shown && !onName && <p className="ws-lede">{shown.club.timezone}</p>}
        </div>
        <div className="admin-actions">
          <button
            type="button"
            className="ws-btn is-icon"
            disabled={busy || loading}
            aria-label={t.refresh}
            title={t.refresh}
            onClick={() => setRevision((v) => v + 1)}
          >
            <RefreshCw size={17} aria-hidden />
          </button>
          {selected === null && (
            <button
              type="button"
              className="ws-btn is-primary directory-create"
              disabled={busy}
              onClick={() => setCreating(true)}
            >
              <Plus size={18} aria-hidden />
              <span>{t.create}</span>
            </button>
          )}
        </div>
      </div>
      )}
      {error && (
        <p role="alert" className="ws-notice is-error">
          {error}
        </p>
      )}
      <Toast message={notice} onDone={() => setNotice("")} />
      {loading && !(selected === null ? clubs.length : shown) && (
        <div role="status" aria-label={t.loading}>
          <SkeletonRows count={3} height={64} avatar={0} />
        </div>
      )}
      <fieldset disabled={busy} className="clubs-fieldset" aria-busy={loading}>
        {creating && (
          <ConfirmDialog form title={t.create} onCancel={() => setCreating(false)}>
            <ClubForm
              t={t}
              error={error}
              cancel={() => setCreating(false)}
              create={async (body) => {
                await run(async () => {
                  const club = await api.create(body);
                  setCreating(false);
                  open(club.id);
                });
              }}
            />
          </ConfirmDialog>
        )}
        {selected === null && !(loading && !clubs.length) && (
          <>
            {!clubs.length && !error && <p className="ws-empty">{t.empty}</p>}
            <div className="clubs-list">
              {clubs.map((c) => (
                <button type="button" key={c.id} onClick={() => open(c.id)}>
                  <Users size={21} strokeWidth={1.8} aria-hidden />
                  <span>
                    <strong>{c.name}</strong>
                    <small>{c.timezone}</small>
                  </span>
                  <ChevronRight size={17} aria-hidden />
                </button>
              ))}
            </div>
            {clubCursor !== null && (
              <button
                type="button"
                className="ws-btn"
                onClick={() =>
                  void run(async () => {
                    const data = await api.list(clubCursor);
                    setClubs((old) => [...old, ...data.items]);
                    setClubCursor(data.next_cursor);
                  }, "")
                }
              >
                {t.next}
              </button>
            )}
          </>
        )}
        {shown && (
          <>
            <div className="clubs-tabs-row">
              <WorkspaceTabs
                label={shown.club.name}
                className="clubs-tabs is-fit"
                value={section}
                onChange={setSection}
                items={sections.map((id) => ({ id, label: t[id], icon: sectionIcons[id] }))}
              />
              {onName && (
                <button
                  type="button"
                  className="ws-btn is-icon clubs-refresh"
                  disabled={busy || loading}
                  aria-label={t.refresh}
                  title={t.refresh}
                  onClick={() => setRevision((v) => v + 1)}
                >
                  <RefreshCw size={17} aria-hidden />
                </button>
              )}
            </div>
            {section === "members" && (
              <>
                <MemberList
                  key={shown.club.id}
                  t={t}
                  detail={shown}
                  revision={revision}
                  run={run}
                  error={error}
                />
                {(cursors.length > 1 || shown.next_cursor !== null) && (
                  <div className="directory-pages">
                    <span />
                    <button
                      type="button"
                      className="ws-btn"
                      disabled={cursors.length === 1}
                      onClick={() => setCursors((old) => old.slice(0, -1))}
                    >
                      {t.previous}
                    </button>
                    <button
                      type="button"
                      className="ws-btn"
                      disabled={shown.next_cursor === null}
                      onClick={() =>
                        setCursors((old) => [...old, shown.next_cursor!])
                      }
                    >
                      {t.next}
                    </button>
                  </div>
                )}
              </>
            )}
            {section === "groups" && (
              <div className="admin-block">
                <p className="ws-lede">{t.groupsNote}</p>
                {shown.groups.length ? (
                  <ul className="admin-list clubs-groups">
                    {shown.groups.map((g) => (
                      <li key={g.id}>
                        <Layers size={19} strokeWidth={1.8} aria-hidden />
                        {g.name}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="ws-empty">{t.noGroups}</p>
                )}
                <GroupForm
                  t={t}
                  create={async (slug, name) => {
                    await run(() => api.createGroup(shown.club.id, slug, name));
                  }}
                />
              </div>
            )}
            {section === "imports" && (
              <ImportPanel
                key={shown.club.id}
                t={t}
                detail={shown}
                run={run}
              />
            )}
            {section === "launch" && (
              <LaunchPanel
                t={t}
                detail={shown}
                run={run}
                refreshAuth={refreshAuth}
              />
            )}
          </>
        )}
      </fieldset>
    </section>
  );
}

function ClubForm({
  t,
  error,
  cancel,
  create,
}: {
  t: Copy;
  error: string | null;
  cancel: () => void;
  create: (body: Omit<Club, "id">) => Promise<void>;
}) {
  const [name, setName] = useState(""),
    [slug, setSlug] = useState(""),
    [short, setShort] = useState(""),
    [timezone, setTimezone] = useState("Europe/Paris"),
    [join, setJoin] = useState(false);
  return (
    <form
      className="ws-form"
      onSubmit={(e) => {
        e.preventDefault();
        void create({
          name: name.trim(),
          slug,
          short_name: short || null,
          timezone,
          self_join_enabled: join,
        });
      }}
    >
      <div className="clubs-form-grid">
        <label>
          {t.name}
          <input
            required
            maxLength={160}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              setSlug(slugify(e.target.value));
            }}
          />
        </label>
        <label>
          {t.slug}
          <input
            required
            minLength={2}
            maxLength={64}
            pattern="[a-z0-9][a-z0-9-]+"
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
          />
        </label>
        <label>
          {t.short}
          <input
            maxLength={40}
            value={short}
            onChange={(e) => setShort(e.target.value)}
          />
        </label>
        <label>
          {t.timezone}
          <input
            required
            value={timezone}
            onChange={(e) => setTimezone(e.target.value)}
          />
        </label>
      </div>
      <label className="clubs-check">
        <input
          type="checkbox"
          checked={join}
          onChange={(e) => setJoin(e.target.checked)}
        />
        {t.selfJoin}
      </label>
      <p className="ws-lede">{t.selfJoinNote}</p>
      {error && <p className="ws-notice is-error">{error}</p>}
      <div className="ws-dialog-actions">
        <button type="button" className="ws-btn" onClick={cancel}>
          {t.cancel}
        </button>
        <button type="submit" className="ws-btn is-primary" {...keepFocusOnPress}>
          {t.create}
        </button>
      </div>
    </form>
  );
}

function GroupForm({
  t,
  create,
}: {
  t: Copy;
  create: (slug: string, name: string) => Promise<void>;
}) {
  const [name, setName] = useState(""),
    [slug, setSlug] = useState("");
  return (
    <form
      className="ws-form clubs-block"
      onSubmit={(e) => {
        e.preventDefault();
        void create(slug, name.trim());
      }}
    >
      <h3>{t.createGroup}</h3>
      <div className="clubs-form-grid">
        <label>
          {t.groupName}
          <input
            required
            maxLength={120}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
              setSlug(slugify(e.target.value));
            }}
          />
        </label>
        <label>
          {t.slug}
          <input
            required
            minLength={2}
            pattern="[a-z0-9][a-z0-9-]+"
            maxLength={64}
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
          />
        </label>
      </div>
      <button type="submit" className="ws-btn is-primary" {...keepFocusOnPress}>
        {t.createGroup}
      </button>
    </form>
  );
}

function AddMember({
  t,
  clubId,
  run,
  error: saveError,
  close,
}: {
  t: Copy;
  clubId: number;
  run: Run;
  error: string | null;
  close: () => void;
}) {
  const [query, setQuery] = useState(""),
    [users, setUsers] = useState<ClubCandidate[]>([]),
    [chosen, setChosen] = useState<Map<number, ClubCandidate>>(new Map()),
    [role, setRole] = useState<Role>("member"),
    [error, setError] = useState(false),
    [searched, setSearched] = useState(false);
  useEffect(() => {
    let live = true;
    setUsers([]);
    setError(false);
    setSearched(false);
    if (!query.trim()) return;
    const timer = window.setTimeout(() => {
      api.candidates(clubId, query)
        .then((data) => {
          if (live) {
            setUsers(data.items);
            setSearched(true);
          }
        })
        .catch(() => {
          if (live) setError(true);
        });
    }, 250);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [query, clubId]);
  const toggle = (user: ClubCandidate, checked: boolean) =>
    setChosen((old) => {
      const next = new Map(old);
      if (checked && next.size < 100) next.set(user.user_id, user);
      else if (!checked) next.delete(user.user_id);
      return next;
    });
  return (
    <ConfirmDialog form title={t.addMember} onCancel={close}>
      <form
        className="ws-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (chosen.size)
            void run(() =>
              api.bulk(clubId, {
                action: "add",
                ids: [...chosen.keys()],
                role,
              }),
            ).then((ok) => {
              if (ok) close();
            });
        }}
      >
        <label>
          {t.search}
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        {users.length > 1 && (
          <label className="clubs-check">
            <input
              type="checkbox"
              checked={users.every((u) => chosen.has(u.user_id))}
              onChange={(e) => {
                const checked = e.target.checked;
                setChosen((old) => {
                  const next = new Map(old);
                  users.forEach((u) => {
                    if (checked && next.size < 100) next.set(u.user_id, u);
                    else if (!checked) next.delete(u.user_id);
                  });
                  return next;
                });
              }}
            />
            {t.selectAccount}
          </label>
        )}
        {users.length > 0 && (
          <div className="clubs-account-results">
            {users.map((u) => (
              <label className="clubs-check" key={u.user_id}>
                <input
                  type="checkbox"
                  checked={chosen.has(u.user_id)}
                  disabled={chosen.size >= 100 && !chosen.has(u.user_id)}
                  onChange={(e) => toggle(u, e.target.checked)}
                />
                <span>
                  {u.display_name}
                  <small>{u.email}</small>
                </span>
              </label>
            ))}
          </div>
        )}
        {searched && !users.length && <p className="ws-empty">{t.noResults}</p>}
        {users.length >= 20 && <p className="ws-lede">{t.searchHint}</p>}
        {error && <p role="alert" className="ws-notice is-error">{t.unavailable}</p>}
        {saveError && <p className="ws-notice is-error">{saveError}</p>}
        <RoleField t={t} value={role} change={setRole} />
        <p aria-live="polite" className="ws-lede">
          {picked(t, chosen.size)}
          {chosen.size > 0 && (
            <> — {[...chosen.values()].map((u) => u.display_name).join(", ")}</>
          )}
        </p>
        <div className="ws-dialog-actions">
          <button type="button" className="ws-btn" onClick={close}>
            {t.cancel}
          </button>
          <button
            type="submit"
            className="ws-btn is-primary"
            disabled={!chosen.size}
            {...keepFocusOnPress}
          >
            {t.attachAccounts} ({chosen.size})
          </button>
        </div>
      </form>
    </ConfirmDialog>
  );
}

function MemberList({
  t,
  detail,
  revision,
  run,
  error,
}: {
  t: Copy;
  detail: ClubDetail;
  revision: number;
  run: Run;
  error: string | null;
}) {
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [adding, setAdding] = useState(false);
  // Tick boxes appear only while choosing members for one action on several.
  const [selecting, setSelecting] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  // The bulk action being filled in, in its own sheet.
  const [bulk, setBulk] = useState<"group" | "role" | null>(null);
  const [role, setRole] = useState<Role>("member"),
    [group, setGroup] = useState(""),
    [publish, setPublish] = useState(false),
    [assignGrant, setAssignGrant] = useState(false);
  const [from, setFrom] = useState(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: detail.club.timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date()),
  );
  const firstId = detail.members[0]?.membership.id;
  useEffect(() => {
    setSelected(new Set());
  }, [firstId]);
  const pageIds = detail.members.map((m) => m.membership.id);
  const ids = pageIds.filter((id) => selected.has(id));
  const edited = detail.members.find((m) => m.membership.id === editing);
  const apply = async (action: "group" | "role" | "remove") => {
    const ok = await run(async () => {
      await api.bulk(detail.club.id, {
        action,
        ids,
        ...(action === "group"
          ? { group_id: group === "none" ? null : Number(group), effective_from: from }
          : action === "role"
            ? { role, can_publish: publish, can_assign_groups: assignGrant }
            : {}),
      });
    });
    if (ok) {
      setSelected(new Set());
      setBulk(null);
      setSelecting(false);
    }
  };
  // A sheet closes once its change is saved; a failure keeps it open.
  const runAndClose: Run = async (fn, message) => {
    const ok = await run(fn, message);
    if (ok) setEditing(null);
    return ok;
  };
  return (
    <div className="clubs-members">
      <div className="clubs-selection">
        {selecting ? (
          <>
            <label className="clubs-check">
              <input
                type="checkbox"
                checked={pageIds.length > 0 && ids.length === pageIds.length}
                onChange={(e) =>
                  setSelected(e.target.checked ? new Set(pageIds) : new Set())
                }
              />
              {t.selectPage} ({pageIds.length})
            </label>
            <span aria-live="polite">{ids.length > 0 && picked(t, ids.length)}</span>
            <button
              type="button"
              className="ws-btn"
              onClick={() => {
                setSelecting(false);
                setSelected(new Set());
              }}
            >
              {t.doneSelecting}
            </button>
          </>
        ) : (
          <>
            <span />
            {pageIds.length > 0 && (
              <button type="button" className="ws-btn" onClick={() => setSelecting(true)}>
                {t.select}
              </button>
            )}
            <button
              type="button"
              className="ws-btn is-primary"
              onClick={() => setAdding(true)}
            >
              <UserPlus size={18} aria-hidden />
              {t.add}
            </button>
          </>
        )}
      </div>
      {adding && (
        <AddMember
          t={t}
          clubId={detail.club.id}
          run={run}
          error={error}
          close={() => setAdding(false)}
        />
      )}
      {bulk && ids.length > 0 && (
        <ConfirmDialog
          form
          title={`${bulk === "group" ? t.bulkGroup : t.bulkRole} · ${picked(t, ids.length)}`}
          onCancel={() => setBulk(null)}
        >
          <form
            className="ws-form"
            onSubmit={(e) => {
              e.preventDefault();
              void apply(bulk);
            }}
          >
            {bulk === "group" && (
              <>
              <label>
                {t.group}
                <select
                  required
                  value={group}
                  onChange={(e) => setGroup(e.target.value)}
                >
                  <option value="">—</option>
                  <option value="none">{t.none}</option>
                  {detail.groups.map((g) => (
                    <option key={g.id} value={g.id}>
                      {g.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {t.from}
                <input
                  required
                  type="date"
                  value={from}
                  onChange={(e) => setFrom(e.target.value)}
                />
              </label>
              </>
            )}
            {bulk === "role" && (
              <>
              <RoleField t={t} value={role} change={setRole} />
              {role === "coach" && (
                <>
                  <label className="clubs-check">
                    <input
                      type="checkbox"
                      checked={publish}
                      onChange={(e) => setPublish(e.target.checked)}
                    />
                    {t.publish}
                  </label>
                  <label className="clubs-check">
                    <input
                      type="checkbox"
                      checked={assignGrant}
                      onChange={(e) => setAssignGrant(e.target.checked)}
                    />
                    {t.assignGrant}
                  </label>
                </>
              )}
              </>
            )}
            {error && (
              <p role="alert" className="ws-notice is-error">
                {error}
              </p>
            )}
            <div className="ws-dialog-actions">
              <button type="button" className="ws-btn" onClick={() => setBulk(null)}>
                {t.cancel}
              </button>
              <button type="submit" {...keepFocusOnPress} className="ws-btn is-primary">
                {t.applySelection}
              </button>
            </div>
          </form>
        </ConfirmDialog>
      )}
      {!detail.members.length && <p className="ws-empty">{t.memberNote}</p>}
      {detail.members.map((m) => (
        <article key={m.membership.id} className="clubs-roster-row">
          {selecting && <label className="clubs-check">
            <input
              type="checkbox"
              aria-label={`${t.choose}: ${m.display_name}`}
              checked={selected.has(m.membership.id)}
              onChange={(e) =>
                setSelected((old) => {
                  const next = new Set(old);
                  if (e.target.checked) next.add(m.membership.id);
                  else next.delete(m.membership.id);
                  return next;
                })
              }
            />
          </label>}
          <button
            type="button"
            className="clubs-roster-open"
            aria-label={`${t.editMember}: ${m.display_name}`}
            onClick={() => setEditing(m.membership.id)}
          >
            <MemberAvatar member={m} size={40} />
            <span>
              <strong>{m.display_name}</strong>
              <small>{m.email}</small>
              <small>
                <b>{t[m.membership.role]}</b> ·{" "}
                {detail.groups.find((g) => g.id === m.assignment?.group_id)
                  ?.name || t.none}
              </small>
            </span>
            <ChevronRight size={17} aria-hidden />
          </button>
        </article>
      ))}
      {/* The roster stays in view while choosing: the actions wait in a bar above the navigation. */}
      {selecting && ids.length > 0 && (
        <div className="clubs-bulk-bar" role="region" aria-label={t.applySelection}>
          <strong>{picked(t, ids.length)}</strong>
          <button type="button" className="ws-btn" onClick={() => setBulk("group")}>
            {t.group}
          </button>
          <button type="button" className="ws-btn" onClick={() => setBulk("role")}>
            {t.role}
          </button>
          <button
            type="button"
            className="ws-btn is-danger"
            onClick={() =>
              void askConfirm({
                title: `${t.bulkRemove} · ${picked(t, ids.length)}`,
                confirmLabel: t.bulkRemove,
                danger: true,
              }).then((ok) => {
                if (ok) void apply("remove");
              })
            }
          >
            {t.removeShort}
          </button>
        </div>
      )}
      {edited && (
        <ConfirmDialog
          form
          title={edited.display_name}
          onCancel={() => setEditing(null)}
        >
          <MemberRow
            key={`${edited.membership.id}-${revision}`}
            t={t}
            member={edited}
            detail={detail}
            run={runAndClose}
            error={error}
          />
        </ConfirmDialog>
      )}
    </div>
  );
}

function RoleField({
  t,
  value,
  change,
}: {
  t: Copy;
  value: Role;
  change: (role: Role) => void;
}) {
  return (
    <label>
      {t.role}
      <select value={value} onChange={(e) => change(e.target.value as Role)}>
        {(["member", "coach", "manager"] as const).map((r) => (
          <option key={r} value={r}>
            {t[r]}
          </option>
        ))}
      </select>
    </label>
  );
}

function MemberRow({
  t,
  member: m,
  detail,
  run,
  error,
}: {
  t: Copy;
  member: Member;
  detail: ClubDetail;
  run: Run;
  error: string | null;
}) {
  const [role, setRole] = useState(m.membership.role),
    [publish, setPublish] = useState(m.membership.can_publish),
    [assignGrant, setAssignGrant] = useState(m.membership.can_assign_groups);
  const [group, setGroup] = useState(
      m.assignment ? String(m.assignment.group_id) : "",
    ),
    [from, setFrom] = useState(
      new Intl.DateTimeFormat("en-CA", {
        timeZone: detail.club.timezone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(new Date()),
    );
  const savedGroup = m.assignment ? String(m.assignment.group_id) : "";
  const roleChanged =
    role !== m.membership.role ||
    publish !== m.membership.can_publish ||
    assignGrant !== m.membership.can_assign_groups;
  const groupChanged = group !== savedGroup;
  return (
    <div className="clubs-member">
      <p className="ws-lede">{m.email}</p>
      <form
        className="ws-form"
        onSubmit={(e) => {
          e.preventDefault();
          // One save: the role and the group go together, each only if it changed.
          void run(async () => {
            if (roleChanged)
              await api.updateMember(detail.club.id, m.membership.id, {
                role,
                can_publish: publish,
                can_assign_groups: assignGrant,
              });
            if (groupChanged)
              await api.assign(
                detail.club.id,
                m.membership.user_id,
                group ? Number(group) : null,
                from,
              );
          });
        }}
      >
        <RoleField t={t} value={role} change={setRole} />
        {role === "coach" && (
          <>
            <label className="clubs-check">
              <input
                type="checkbox"
                checked={publish}
                onChange={(e) => setPublish(e.target.checked)}
              />
              {t.publish}
            </label>
            <label className="clubs-check">
              <input
                type="checkbox"
                checked={assignGrant}
                onChange={(e) => setAssignGrant(e.target.checked)}
              />
              {t.assignGrant}
            </label>
          </>
        )}
        <label>
          {t.group}
          <select value={group} onChange={(e) => setGroup(e.target.value)}>
            <option value="">{t.none}</option>
            {detail.groups.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name}
              </option>
            ))}
          </select>
        </label>
        {groupChanged && (
          <label>
            {t.from}
            <input
              type="date"
              required
              value={from}
              onChange={(e) => setFrom(e.target.value)}
            />
          </label>
        )}
        {error && <p className="ws-notice is-error">{error}</p>}
        <button
          type="submit"
          className="ws-btn is-primary is-wide"
          disabled={!roleChanged && !groupChanged}
          {...keepFocusOnPress}
        >
          {t.save}
        </button>
      </form>
      <button
        type="button"
        className="ws-link clubs-remove"
        onClick={() => {
          void askConfirm({ title: t.removeConfirm, confirmLabel: t.remove, danger: true }).then((ok) => {
            if (ok) void run(() => api.removeMember(detail.club.id, m.membership.id));
          });
        }}
      >
        {t.remove}
      </button>
    </div>
  );
}

function ImportPanel({
  t,
  detail,
  run,
}: {
  t: Copy;
  detail: ClubDetail;
  run: Run;
}) {
  const [bundles, setBundles] = useState<{ id: string; label: string }[]>([]),
    [loadError, setLoadError] = useState(false);
  const [bundle, setBundle] = useState(""),
    [season, setSeason] = useState(""),
    [beginner, setBeginner] = useState(""),
    [advanced, setAdvanced] = useState("");
  const [preview, setPreview] = useState<ImportPreview | null>(null),
    [confirmed, setConfirmed] = useState(false);
  useEffect(() => {
    let live = true;
    api
      .bundles(detail.club.id)
      .then((data) => {
        if (live) setBundles(data.items);
      })
      .catch(() => {
        if (live) setLoadError(true);
      });
    return () => {
      live = false;
    };
  }, [detail.club.id]);
  const input = {
    bundle_id: bundle,
    season_start: season,
    groups: { beginners: Number(beginner), advanced: Number(advanced) },
  };
  const change = (fn: () => void) => {
    fn();
    setPreview(null);
    setConfirmed(false);
  };
  return (
    <div className="clubs-import">
      <p className="ws-lede">{t.importNote}</p>
      {loadError ? (
        <p role="alert" className="ws-notice is-error">{t.unavailable}</p>
      ) : !bundles.length ? (
        <p className="ws-empty">{t.noBundles}</p>
      ) : (
        <form
          className="ws-form clubs-block"
          onSubmit={(e) => {
            e.preventDefault();
            setPreview(null);
            setConfirmed(false);
            void run(async () => {
              setPreview(await api.preview(detail.club.id, input));
            }, "");
          }}
        >
          <div className="clubs-form-grid">
            <label>
              {t.bundles}
              <select
                required
                value={bundle}
                onChange={(e) => change(() => setBundle(e.target.value))}
              >
                <option value="">—</option>
                {bundles.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {t.season}
              <input
                type="date"
                required
                value={season}
                onChange={(e) => change(() => setSeason(e.target.value))}
              />
            </label>
            {(
              [
                ["beginners", beginner, setBeginner],
                ["advanced", advanced, setAdvanced],
              ] as const
            ).map(([key, value, setter]) => (
              <label key={key}>
                {t[key]}
                <select
                  required
                  value={value}
                  onChange={(e) => change(() => setter(e.target.value))}
                >
                  <option value="">—</option>
                  {detail.groups.map((g) => (
                    <option key={g.id} value={g.id}>
                      {g.name}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <button type="submit" className="ws-btn is-primary" {...keepFocusOnPress}>
            {t.preview}
          </button>
        </form>
      )}
      {preview && (
        <section className="clubs-block">
          <h3>{t.review}</h3>
          <dl className="clubs-counts">
            {(
              [
                "create",
                "update",
                "unchanged",
                "conflict",
                "missing_from_source",
              ] as const
            ).map((key, i) => (
              <div key={key}>
                <dt>
                  {
                    [t.created, t.updated, t.unchanged, t.conflicts, t.missing][
                      i
                    ]
                  }
                </dt>
                <dd>{preview.summary.training[key]}</dd>
              </div>
            ))}
          </dl>
          <p>
            {t.drafts}: {preview.summary.competitions.draft || 0} ·{" "}
            {t.resources}: {preview.summary.resources?.create || 0} ·{" "}
            {t.sourceLinks}: {preview.summary.link_sources?.create || 0}
          </p>
          <p>{t.conflictNote}</p>
          <div className="clubs-table-wrap">
            <table>
              <thead>
                <tr>
                  <th>{t.date}</th>
                  <th>{t.group}</th>
                  <th>{t.venue}</th>
                  <th>{t.action}</th>
                </tr>
              </thead>
              <tbody>
                {preview.plan.training.flatMap((g) =>
                  (["create", "update"] as const).flatMap((action) =>
                    g[action].map((slot) => (
                      <tr key={slot.key}>
                        <td>
                          {slot.provenance
                            ? `${slot.provenance.local_date} ${slot.provenance.start_local}–${slot.provenance.end_local}`
                            : new Date(`${slot.starts_at}Z`).toLocaleString(
                                undefined,
                                { timeZone: detail.club.timezone },
                              )}
                        </td>
                        <td>{g.group_key || slot.key.split(":")[2]}</td>
                        <td>{slot.venue_name}</td>
                        <td>{action === "create" ? t.created : t.updated}</td>
                      </tr>
                    )),
                  ),
                )}
              </tbody>
            </table>
          </div>
          <label className="clubs-check">
            <input
              type="checkbox"
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            {t.confirmImport}
          </label>
          <button
            type="button"
            className="ws-btn is-primary"
            disabled={!confirmed}
            onClick={() =>
              void run(async () => {
                try {
                  await api.apply(detail.club.id, {
                    ...input,
                    plan_hash: preview.plan_hash,
                    batch_id: preview.batch_id,
                  });
                } finally {
                  setPreview(null);
                  setConfirmed(false);
                }
              }, t.applied)
            }
          >
            {t.apply}
          </button>
        </section>
      )}
    </div>
  );
}

function LaunchPanel({
  t,
  detail,
  run,
  refreshAuth,
}: {
  t: Copy;
  detail: ClubDetail;
  run: Run;
  refreshAuth: () => Promise<void>;
}) {
  const [checks, setChecks] = useState(checksInitial);
  const lang = useTranslation().i18n.resolvedLanguage;
  const r = detail.readiness;
  const rows = [
    [t.managers, r.managers > 0, r.managers],
    [t.readyGroups, r.groups > 0, r.groups],
    [
      t.assigned,
      r.unassigned_members === 0,
      r.unassigned_members === 0 ? "" : `${r.unassigned_members} ${t.none}`,
    ],
    [t.events, r.occurrences > 0, r.occurrences],
    [
      t.worker,
      !r.problems.includes("scheduled_checks_missing"),
      r.scheduled_checks,
    ],
  ] as const;
  return (
    <div className="clubs-block">
      <div className="clubs-heading">
        <h3>
          <CalendarDays size={18} />
          {detail.calendar_enabled ? t.on : t.off}
        </h3>
        {detail.calendar_enabled && (
          <CheckCircle2 size={20} className="text-app-accent" />
        )}
      </div>
      <p>{t.global}</p>
      <h4>{t.preparation}</h4>
      <ul className="clubs-readiness">
        {rows.map(([label, okay, value]) => (
          <li key={label}>
            {okay ? (
              <CheckCircle2 size={18} className="is-ok" aria-label={t.done} />
            ) : (
              <Circle size={18} aria-label={t.todo} />
            )}
            <span>{label}</span>
            <strong>{value}</strong>
          </li>
        ))}
      </ul>
      <p>{t.operator}</p>
      {r.problems.some(
        (p) =>
          ![
            "manager_missing",
            "groups_missing",
            "members_unassigned",
            "events_missing",
            "scheduled_checks_missing",
          ].includes(p),
      ) && (
        <p role="alert" className="ws-notice is-error">
          {t.alertProblem}
        </p>
      )}
      {r.last_check_at && (
        <p>{new Date(`${r.last_check_at}Z`).toLocaleString(lang)}</p>
      )}
      {!detail.calendar_enabled && (
        <div className="clubs-checks">
          {(Object.keys(checks) as (keyof typeof checks)[]).map((key) => (
            <label key={key} className="clubs-check">
              <input
                type="checkbox"
                checked={checks[key]}
                onChange={(e) =>
                  setChecks((old) => ({ ...old, [key]: e.target.checked }))
                }
              />
              {t[key]}
            </label>
          ))}
        </div>
      )}
      <button
        type="button"
        className={`ws-btn ${detail.calendar_enabled ? "is-danger" : "is-primary"}`}
        disabled={
          !detail.calendar_enabled &&
          (r.problems.length > 0 || !Object.values(checks).every(Boolean))
        }
        onClick={() => {
          void askConfirm({
            title: detail.calendar_enabled ? t.pauseConfirm : t.enableConfirm,
            confirmLabel: detail.calendar_enabled ? t.pause : t.enable,
            danger: detail.calendar_enabled,
          }).then((ok) => {
            if (ok) void run(async () => {
              await api.activate(
                detail.club.id,
                !detail.calendar_enabled,
                checks,
              );
              await refreshAuth();
            });
          });
        }}
      >
        {detail.calendar_enabled ? t.pause : t.enable}
      </button>
    </div>
  );
}
