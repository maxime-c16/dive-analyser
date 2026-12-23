import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { api } from "../services/api";
import { diveCodeName } from "../i18n/diveNames";
import { scoreNumber } from "../components/evaluation/scoreFormatting";
import "./ddLookup.css";

/** The official-formula table, kept on the device so the lookup works offline. */
export type DDTable = { reference_id: string; heights: string[]; dives: Record<string, Record<string, number>> };

const TABLE_KEY = "dd-table";
const HEIGHT_KEY = "dd-lookup-height";
export const HEIGHTS = ["1m", "3m", "5m", "7.5m", "10m"];
const POSITIONS = ["B", "C", "A", "D"];
const GROUPS = [1, 2, 3, 4, 5, 6];

function storedTable(): DDTable | null {
  try {
    const value = JSON.parse(localStorage.getItem(TABLE_KEY) ?? "null");
    return value && typeof value.dives === "object" ? value : null;
  } catch {
    return null;
  }
}

/** How divers write a dive: `107b`, `107 B`, `5253b`, `107B 3m`, `109c 7,5m`. */
export function parseDiveQuery(text: string): { number: string; position: string | null; height: string | null } | null {
  const match = text.trim().match(/^(\d{3,4})\s*([abcd])?(?:\s*(1|3|5|7[.,]5|7|10)\s*m?)?$/i);
  if (!match) return null;
  const height = match[3] ? `${match[3].replace(",", ".").replace(/^7$/, "7.5")}m` : null;
  return { number: match[1], position: match[2]?.toUpperCase() ?? null, height };
}

const heightLabel = (height: string) => height.replace("m", " m");

export default function DDLookup() {
  const { t, i18n } = useTranslation();
  const lang = i18n.language?.startsWith("fr") ? "fr" : "en";
  const [params, setParams] = useSearchParams();
  const [table, setTable] = useState<DDTable | null>(storedTable);
  const [failed, setFailed] = useState(false);
  const [text, setText] = useState(() => [params.get("code"), params.get("height")].filter(Boolean).join(" "));
  const [height, setHeight] = useState(() => params.get("height") ?? localStorage.getItem(HEIGHT_KEY) ?? "3m");
  const [group, setGroup] = useState<number | null>(null);

  useEffect(() => {
    let live = true;
    api.get<DDTable>("/api/v1/dd/table").then(({ data }) => {
      if (!live) return;
      setTable(data);
      try { localStorage.setItem(TABLE_KEY, JSON.stringify(data)); } catch { /* full storage: online only */ }
    }).catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, []);

  const query = parseDiveQuery(text);
  useEffect(() => {
    if (query?.height && query.height !== height) chooseHeight(query.height);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query?.height]);
  function chooseHeight(next: string) {
    setHeight(next);
    try { localStorage.setItem(HEIGHT_KEY, next); } catch { /* not remembered */ }
  }
  function typed(value: string) {
    setText(value);
    const parsed = parseDiveQuery(value);
    setParams(parsed ? { code: `${parsed.number}${parsed.position ?? ""}` } : {}, { replace: true });
  }

  // Positions side by side for the number: 107 shows 107B and 107C.
  const variants = query && table
    ? POSITIONS.filter(p => !query.position || p === query.position)
      .map(p => `${query.number}${p}`).filter(code => table.dives[code])
    : [];
  const numbers = useMemo(() => group && table
    ? [...new Set(Object.keys(table.dives).filter(code => code.startsWith(String(group))).map(code => code.slice(0, -1)))]
      .sort((a, b) => a.length - b.length || a.localeCompare(b))
    : [], [group, table]);

  return <main className="dd-lookup">
    <h1>{t("ddLookup.title")}</h1>
    <label className="dd-lookup-input">
      <span className="sr-only">{t("ddLookup.inputLabel")}</span>
      <input value={text} onChange={event => typed(event.target.value)} placeholder="107B 3m" autoFocus
        inputMode="text" autoCapitalize="characters" autoComplete="off" spellCheck={false} aria-label={t("ddLookup.inputLabel")} />
    </label>
    <div className="dd-lookup-heights" role="radiogroup" aria-label={t("ddLookup.height")}>
      {HEIGHTS.map(value => <button key={value} type="button" role="radio" aria-checked={value === height}
        onClick={() => chooseHeight(value)}>{heightLabel(value)}</button>)}
    </div>

    {!table && (failed ? <p role="alert">{t("ddLookup.offline")}</p> : <p>{t("common.loading")}</p>)}
    {table && query && !variants.length && <p className="dd-lookup-none">{t("ddLookup.unknown", { code: text.trim().toUpperCase() })}</p>}
    {variants.length > 0 && <div className="dd-lookup-results">
      {variants.map(code => {
        const values = table!.dives[code];
        const name = diveCodeName(code, lang);
        return <section key={code} className="dd-lookup-card" aria-label={code}>
          <h2><b>{code}</b>{name !== code && <span>{name}</span>}</h2>
          <p className="dd-lookup-value">
            {values[height] != null
              ? <><span className="dd-lookup-dd">{scoreNumber(values[height], i18n.language)}</span> <span>{heightLabel(height)}</span></>
              : <span className="dd-lookup-undefined">{t("ddLookup.undefined", { height: heightLabel(height) })}</span>}
          </p>
          <ul className="dd-lookup-row">
            {HEIGHTS.map(h => <li key={h} aria-current={h === height || undefined}>
              <span>{heightLabel(h)}</span><b>{values[h] != null ? scoreNumber(values[h], i18n.language) : "—"}</b>
            </li>)}
          </ul>
        </section>;
      })}
    </div>}

    {!query && table && <section className="dd-lookup-browse" aria-label={t("ddLookup.browse")}>
      <h2>{t("ddLookup.browse")}</h2>
      <div className="dd-lookup-groups">
        {GROUPS.map(g => <button key={g} type="button" aria-pressed={group === g} onClick={() => setGroup(group === g ? null : g)}>
          {g} · {t(`ddLookup.groups.${g}`)}</button>)}
      </div>
      {numbers.length > 0 && <div className="dd-lookup-numbers">
        {numbers.map(number => <button key={number} type="button" onClick={() => typed(number)}>{number}</button>)}
      </div>}
    </section>}
    <p className="dd-lookup-source">{t("ddLookup.source")}</p>
  </main>;
}
// ci probe
