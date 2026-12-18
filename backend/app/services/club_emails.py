"""The club emails: what brings a plongeur back to the app.

One look for all of them: ``email_art.STYLE`` colours both the generated
pictures and the HTML around them. Each email is a short stack of
pictures, one-tap pills and one button. Every picture carries its words as alt
text, falls back to those words as a heading when it cannot be drawn, and the
plain-text part says it all again.

``photos`` is always poster bytes keyed by dive id; a plongeon without one is
simply left out of the pictures. ``react_url`` is the reaction page with its
token; the dive and the kind are appended per pill.
"""
import html
from email.message import EmailMessage
from typing import Optional

from app.services import email_art as art
from app.services import reaction_catalog
from app.services.email_service import _assemble

STYLE = art.STYLE
_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
_RANK = {letter: index for index, letter in enumerate("FBMGP")}
BRAVO = "👏 Bravo"
# What the email offers beside the bravo, by occasion (the app has the whole catalog).
MOMENT_REACTIONS = {"first": ("unlocked", "hauteur"), "perfect": ("trou", "dix")}
WINNER_REACTIONS = ("elite",)
_BADGES = {"P": "PARFAIT", "G": "BON"}
PREFIX = "[Dive Analyser]"


def _hex(colour) -> str:
    return "#%02x%02x%02x" % tuple(colour)


def _names(names: list[str], total: int = 0) -> str:
    """"Léa, Tom et Inès"; with ``total`` above the names given, "Léa, Tom et 3 autres"."""
    names = list(dict.fromkeys(names))
    more = max(0, total - len(names))
    if more:
        return ", ".join(names) + f" et {more} autre{'s' if more > 1 else ''}"
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " et " + names[-1]


# Gmail's dark mode recolours HTML backgrounds and text (a dark email comes out
# light, and white text comes out near-black). Three guards:
# - backgrounds are also set as a gradient, which it leaves alone;
# - buttons and pills are pictures;
# - HTML text uses colours of about 50 % lightness: flipping their lightness
#   gives almost the same colour, so they read on the dark ground either way.
#   (Blend-mode tricks were tried and did not hold in Gmail on iOS.)
_WORDS, _QUIET = "#45b8a4", "#6f8a90"
_HEAD = '<html><head><meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark"></head>'


class _Mail:
    """Stacks blocks in the style's colours and keeps the text part in step."""

    def __init__(self, style: art.Style, hello: str = ""):
        self.style = style
        self.ink, self.soft, self.body = _WORDS, _QUIET, _hex(style.body)
        self.html: list[str] = []
        self.text: list[str] = []
        self.images: list[tuple[str, bytes, str]] = []
        if hello:
            self._words(html.escape(hello), f"margin:0 0 14px 0;font-size:15px;color:{self.soft};")

    def _words(self, inner: str, look: str) -> None:
        self.html.append(f'<div style="{look}">{inner}</div>')

    def _drawn(self, made, alt: str, url: str, look: str, fluid: bool) -> Optional[str]:
        """A linked picture of a button or a pill; None when it could not be drawn."""
        if not made:
            return None
        data, width, height = made
        cid = f"ui-{len(self.images)}"
        self.images.append((cid, data, "png"))
        size = "width:100%;max-width:560px;height:auto;" if fluid else f"width:{width}px;height:{height}px;"
        return (f'<a href="{html.escape(url)}" style="text-decoration:none;{look}">'
                f'<img src="cid:{cid}" width="{width}" height="{height}" alt="{html.escape(alt)}" '
                f'style="display:{"block" if fluid else "inline-block"};{size}border:0;vertical-align:middle;'
                f'color:{self.ink};font-size:16px;font-weight:800;" /></a>')

    def picture(self, key: str, data: Optional[bytes], words: str, link: str) -> None:
        """A generated picture, or its words as a heading when there is none."""
        self.text.append(words)
        if not data:
            self._words(html.escape(words), f"margin:26px 0 0 0;font-size:30px;line-height:1.1;font-weight:800;color:{self.ink};")
            return
        self.images.append((f"art-{key}", data, "jpeg"))
        self.html.append(
            f'<div style="margin:26px 0 0 0;"><a href="{html.escape(link)}" style="text-decoration:none;">'
            f'<img src="cid:art-{key}" width="560" alt="{html.escape(words)}" style="display:block;width:100%;'
            f'max-width:560px;height:auto;border:0;border-radius:26px;color:{self.ink};font-size:20px;font-weight:800;" /></a></div>')

    def button(self, label: str, url: str, primary: bool = True) -> None:
        self.text.append(f"{label} :\n{url}")
        drawn = self._drawn(art.button(self.style, label.upper(), primary), label, url, "display:block;", fluid=True)
        if drawn is None:
            drawn = (f'<a href="{html.escape(url)}" style="display:block;text-align:center;color:{self.ink};'
                     f'border:3px solid {self.ink};border-radius:999px;text-decoration:none;'
                     f'font-size:18px;font-weight:800;padding:16px 24px;">{html.escape(label)}&nbsp;→</a>')
        self.html.append(f'<div style="margin:22px 0 0 0;">{drawn}</div>')

    def pills(self, prompt: str, items: list[tuple[str, str, bool]]) -> None:
        """One-tap answers: (label, url, filled)."""
        if not items:
            return
        chips = ""
        for label, url, filled in items:
            drawn = self._drawn(art.pill(self.style, label.upper(), filled), label, url,
                                "display:inline-block;margin:0 8px 8px 0;", fluid=False)
            chips += drawn or (
                f'<a href="{html.escape(url)}" style="display:inline-block;margin:0 8px 8px 0;padding:11px 18px;'
                f'border-radius:999px;border:2px solid {self.ink};text-decoration:none;font-size:15px;font-weight:700;'
                f'color:{self.ink};">{html.escape(label)}</a>')
        self.text.append(prompt + "\n" + "\n".join(f"- {label} : {url}" for label, url, _filled in items))
        self._words(html.escape(prompt), f"margin:16px 0 10px 0;font-size:16px;font-weight:700;color:{self.ink};")
        self.html.append(f'<div style="margin:0;">{chips}</div>')

    def lines(self, rows: list[tuple[str, str]]) -> None:
        """Who did what: (name, what)."""
        self.text.append("\n".join(f"{name} : {what}" for name, what in rows))
        for index, (name, what) in enumerate(rows):
            self._words(f'<strong>{html.escape(name)}</strong> <span style="color:{self.soft};">· {html.escape(what)}</span>',
                        f"margin:{16 if index == 0 else 6}px 0 0 0;font-size:16px;color:{self.ink};")

    def say(self, words: str) -> None:
        """A plain sentence."""
        self.text.append(words)
        self._words(html.escape(words), f"margin:16px 0 0 0;font-size:16px;color:{self.ink};")

    def note(self, words: str, url: str = "") -> None:
        self.text.append(f"{words} : {url}" if url else words)
        inner = (f'<a href="{html.escape(url)}" style="color:{self.soft};">{html.escape(words)}</a>' if url
                 else html.escape(words))
        self._words(inner, f"margin:16px 0 0 0;font-size:13px;text-align:center;color:{self.soft};")

    def build(self, subject: str, greeting: str, settings_url: str) -> EmailMessage:
        ground = f"background-color:{self.body};background-image:linear-gradient({self.body},{self.body});"
        self.text.append(f"Tu reçois ce mail parce que tu suis les séances sur Dive Analyser. Gérer les mails : {settings_url}")
        self._words("Tu reçois ce mail parce que tu suis les séances sur Dive Analyser. "
                    f'<a href="{html.escape(settings_url)}" style="color:{self.soft};">Gérer les mails</a>.',
                    f"margin:34px 0 0 0;font-size:12px;color:{self.soft};")
        page = (
            _HEAD + f'<body class="body" style="margin:0;padding:0;{ground}">'
            f'<div style="margin:0;padding:0;{ground}">'
            f'<div style="max-width:560px;margin:0 auto;padding:22px 14px 26px 14px;font-family:{_FONT};color:{self.ink};">'
            + "".join(self.html) + "</div></div></body></html>"
        )
        text = f"{greeting},\n\n" + "\n\n".join(part for part in self.text if part) + "\n"
        return _assemble(f"{PREFIX} {subject}", text, page, self.images)


def _react(react_url: str, dive_id: int, kind: str) -> str:
    return f"{react_url}&d={dive_id}&k={kind}"


def _cards(items: list[dict], photos: dict[int, bytes], tag) -> list[art.Card]:
    return [(photos[item["id"]], tag(item), item.get("badge")) for item in items if item["id"] in photos]


def render_session_email(
    *,
    recipient_name: str,
    diver_name: str,
    depositor_name: Optional[str],
    session_label: str,
    session_day: int,
    divers: int,
    total: int,
    own: list[dict],
    own_total: int,
    others: list[dict],
    moment: Optional[dict],
    claim_url: str,
    react_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """Delivery: your plongeons among everyone's, with one-tap reactions.

    ``own``/``others`` items: {id, dive_code, height, performance?, diver_name?}.
    ``moment`` adds ``headline`` and ``kind`` ("first" or "perfect").
    """
    plural = "s" if own_total > 1 else ""
    numbers = f"{divers} plongeurs, {total} plongeons en tout, dont {own_total} à toi." if divers > 1 else ""
    filmed = f" · filmé par {depositor_name}" if depositor_name else ""
    session = f"Séance du {session_label}" if session_label else "Ta dernière séance"
    mail = _Mail(style, f"Salut {recipient_name}{filmed}")

    # Best plongeon last: the fan draws back to front.
    best = sorted((d for d in own if d["id"] in photos), key=lambda d: (_RANK.get(d.get("performance"), -1), d["id"]))[-3:]
    stats = [(own_total, "À TOI")]
    if divers > 1:
        stats = [(divers, "PLONGEURS"), (total, "PLONGEONS")] + stats
    mail.picture(
        "hero",
        art.hero(style, kicker=(session_label or "ta dernière séance").upper(),
                 headline=[f"{own_total} PLONGEON{plural.upper()}", "DANS LA BOÎTE"],
                 cards=[(photos[d["id"]], d["dive_code"], _BADGES.get(d.get("performance"))) for d in best],
                 ghost=str(session_day or ""), stats=stats, seed=best[-1]["id"] if best else 0),
        f"{session} : {own_total} plongeon{plural} dans la boîte. {numbers}".strip(), claim_url)
    codes = ", ".join(f"{d['dive_code']} {d['height']}" for d in own)
    more = f" + {own_total - len(own)}" if own_total > len(own) else ""
    mail.text.append(f"Les plongeons de {diver_name} : {codes}{more}")
    mail.button("Voir les vidéos", claim_url)

    if moment:
        first = moment.get("kind") == "first"
        name = moment["diver_name"]
        mail.picture(
            "moment",
            art.feature(style, badge="PREMIÈRE FOIS" if first else "PARFAIT", big=moment["dive_code"],
                        small=f"{name.upper()} L’A PASSÉ" if first else f"BIEN JOUÉ {name.upper()}",
                        photo=photos.get(moment["id"]), ghost="1" if first else "", seed=moment["id"]),
            moment["headline"], claim_url)
        mail.pills(f"Un petit mot pour {name} :", [(BRAVO, _react(react_url, moment["id"], "like"), True)] + [
            (reaction_catalog.label(kind), _react(react_url, moment["id"], kind), False)
            for kind in MOMENT_REACTIONS["first" if first else "perfect"]])
    rest = [d for d in others if not moment or d["id"] != moment["id"]]
    if rest:
        mail.picture(
            "others",
            art.row(style, kicker="AUSSI AU BASSIN", seed=rest[0]["id"],
                    cards=_cards(rest, photos, lambda d: f"{d['diver_name'].upper()} · {d['dive_code']}")),
            "Aussi au bassin : " + _names([d["diver_name"] for d in rest]), claim_url)
        mail.pills("Envoie un bravo :", [(f"👏 {d['diver_name']}", _react(react_url, d["id"], "like"), False) for d in rest])
    mail.note("Télécharger toutes les vidéos", claim_url + "&action=download")
    # Sent to the plongeur themself most of the time: the name only helps a parent or a coach.
    whose = "" if diver_name == recipient_name else f"{diver_name} : "
    when = f" ({session_label})" if session_label else ""
    return mail.build(f"{whose}{own_total} plongeon{plural} en ligne{when}", f"Salut {recipient_name}", settings_url)


# A diver's firsts (services/dive_moments): picture badge, line wording.
_FIRSTS = {
    "first_perfect": ("PREMIER PARFAIT", "premier parfait"),
    "first_height": ("NOUVELLE HAUTEUR", "premier plongeon à cette hauteur"),
    "first_success": ("PREMIER RÉUSSI", "premier réussi"),
    "first_dive": ("PREMIÈRE FOIS", "premier enregistré"),
}


def _count(count: int, word: str, plural: str = "") -> str:
    return f"{count} {word if count == 1 else (plural or word + 's')}"


def _metres(height: str) -> str:
    return height[:-1] + " m" if height.endswith("m") and not height.endswith(" m") else height


def render_week_email(
    *,
    recipient_name: str,
    week_label: str,
    this: dict,
    before: dict,
    best: list[dict],
    firsts: list[dict],
    people: list[tuple[str, str]],
    people_total: int,
    week_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """Monday morning: your week.

    ``this``: {dives, firsts, reactions (comments included), views, viewers};
    ``before``: {dives, reactions, views} of the week before. ``best``: up to
    three plongeons {id, dive_code, performance}, best last. ``firsts``:
    {id, kind, dive_code, height}, milestones first. ``people``: one
    (name, what they did) per person, most involved first.
    """
    dives, social = this["dives"], this["reactions"]
    milestones = [m for m in firsts if m["kind"] != "first_dive"]
    # A dive landed for the first time this week is told once, as the milestone.
    told = {(m["dive_code"], m["height"]) for m in milestones}
    quiet = [m for m in firsts if m["kind"] == "first_dive" and (m["dive_code"], m["height"]) not in told]
    this = {**this, "firsts": len(milestones) + len(quiet)}
    mail = _Mail(style, f"Salut {recipient_name}")
    stats = [(dives, "PLONGEONS" if dives > 1 else "PLONGEON"),
             (this["firsts"], "PREMIÈRES FOIS" if this["firsts"] > 1 else "PREMIÈRE FOIS"),
             (social, "RÉACTIONS" if social > 1 else "RÉACTION"),
             (this["views"], "VUES" if this["views"] > 1 else "VUE")]
    stats = [stat for stat in stats if stat[0]][:3]  # an empty tile says nothing
    big = _count(dives, "PLONGEON") if dives else _count(social, "RÉACTION")
    said = [part for count, part in ((dives, _count(dives, "plongeon")),
                                     (this["firsts"], _count(this["firsts"], "première fois", "premières fois")),
                                     (social, _count(social, "réaction"))) if count]
    words = f"Ta semaine du {week_label} : " + (", ".join(said) or _count(this["views"], "vue")) + "."
    mail.picture(
        "hero",
        art.hero(style, kicker=f"DU {week_label}".upper(), headline=["TA SEMAINE", big.upper()],
                 cards=[(photos[d["id"]], d["dive_code"], _BADGES.get(d.get("performance"))) for d in best if d["id"] in photos],
                 stats=stats, seed=best[-1]["id"] if best else 0),
        words, week_url)

    # Next to the week before.
    compared = []
    for key, word, plural in (("dives", "plongeon", ""), ("reactions", "réaction", ""), ("views", "vue dans Pour toi",
                                                                                         "vues dans Pour toi")):
        now, then = this[key], before.get(key, 0)
        if now or then:
            change = now - then
            compared.append(_count(now, word, plural) + (f" ({'+' if change > 0 else ''}{change})" if change else " (=)"))
    if compared:
        mail.say("Par rapport à la semaine d’avant : " + ", ".join(compared) + ".")

    if milestones:
        top = milestones[0]
        badge, line = _FIRSTS[top["kind"]]
        mail.picture(
            "moment",
            art.feature(style, badge=badge, big=top["dive_code"], small=_metres(top["height"]).upper(),
                        photo=photos.get(top["id"]), seed=top["id"]),
            f"{top['dive_code']} à {_metres(top['height'])} : {line}.", week_url)
        # The feature (or its words, without a picture) already tells the first one.
        mail.lines([(f"{m['dive_code']} à {_metres(m['height'])}", _FIRSTS[m["kind"]][1]) for m in milestones[1:6]])
    if quiet:
        codes = ", ".join(f"{m['dive_code']} à {_metres(m['height'])}" for m in quiet[:6])
        more = f" et {_count(len(quiet) - 6, 'autre')}" if len(quiet) > 6 else ""
        mail.say(f"{_count(len(quiet), 'premier plongeon enregistré', 'premiers plongeons enregistrés')} : {codes}{more}.")

    if people:
        mail.say("Ils ont réagi :" if people_total > 1 else "Une réaction :")
        mail.lines(people)
        if people_total > len(people):
            mail.say(f"+ {_count(people_total - len(people), 'autre personne', 'autres personnes')}")
    if this["views"]:
        mail.say(f"Tes plongeons ont été vus {this['views']} fois dans Pour toi, "
                 f"par {_count(this['viewers'], 'personne')}.")
    mail.button("Voir mes plongeons", week_url)

    parts = [part for count, part in (
        (dives, _count(dives, "plongeon")),
        (this["firsts"], _count(this["firsts"], "première fois", "premières fois")),
        (social, _count(social, "réaction")),
    ) if count] or [_count(this["views"], "vue dans Pour toi", "vues dans Pour toi")]
    return mail.build("Ta semaine : " + ", ".join(parts), f"Salut {recipient_name}", settings_url)


def render_vote_email(
    *,
    recipient_name: str,
    session_label: str,
    candidates: list[dict],
    vote_url: str,
    session_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """Evening of the session: pick the plongeon du jour in one tap.

    ``candidates``: {id, dive_code, diver_name}, never the recipient's own.
    """
    mail = _Mail(style, f"Salut {recipient_name}" + (f" · séance du {session_label}" if session_label else ""))
    mail.picture(
        "hero",
        art.row(style, kicker="PLONGEON DU JOUR", headline="À TOI DE JUGER", seed=candidates[0]["id"] if candidates else 0,
                cards=_cards(candidates, photos, lambda d: f"{d['diver_name'].upper()} · {d['dive_code']}")),
        "Plongeon du jour, à toi de juger : " + _names([f"{d['diver_name']} ({d['dive_code']})" for d in candidates]) + ".",
        session_url)
    mail.pills("Tu votes pour qui ?", [(f"{d['diver_name']} · {d['dive_code']}", _react(vote_url, d["id"], "vote"), False)
                                  for d in candidates])
    mail.button("Revoir la séance", session_url, primary=False)
    mail.note("Un seul vote par séance, verdict demain.")
    return mail.build("Plongeon du jour : tu votes pour qui ?" + (f" ({session_label})" if session_label else ""),
                      f"Salut {recipient_name}", settings_url)


def render_result_email(
    *,
    recipient_name: str,
    session_label: str,
    winner: dict,
    is_winner: bool,
    dive_url: str,
    react_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """The morning after the vote. ``winner``: {id, dive_code, diver_name, votes}."""
    name, code, votes = winner["diver_name"], winner["dive_code"], winner["votes"]
    voices = f"{votes} VOIX"
    words = (f"Bien joué, ton {code} rafle le plongeon du jour ({votes} voix)." if is_winner
             else f"{name} rafle le plongeon du jour avec son {code} ({votes} voix).")
    subject = (f"Ton {code} rafle le plongeon du jour ({votes} voix)" if is_winner
               else f"{name} rafle le plongeon du jour ({code}, {votes} voix)")
    mail = _Mail(style, f"Salut {recipient_name}" + (f" · séance du {session_label}" if session_label else ""))
    mail.picture(
        "hero",
        art.feature(style, badge="PLONGEON DU JOUR", big="C’EST TOI" if is_winner else code,
                    small=f"TON {code} · {voices}" if is_winner else f"{name.upper()} · {voices}",
                    photo=photos.get(winner["id"]), tag=code if is_winner else "", ghost="1", seed=winner["id"]),
        words, dive_url)
    if not is_winner:
        mail.pills(f"Un bravo pour {name} ?", [(BRAVO, _react(react_url, winner["id"], "like"), True)] + [
            (reaction_catalog.label(kind), _react(react_url, winner["id"], kind), False) for kind in WINNER_REACTIONS])
    mail.button("Revoir mon plongeon" if is_winner else "Voir son plongeon", dive_url)
    return mail.build(subject, f"Salut {recipient_name}", settings_url)


def render_then_now_email(
    *,
    recipient_name: str,
    dive_code: str,
    gap_label: str,
    then: dict,
    now: dict,
    compare_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """The same plongeon, some months apart. ``then``/``now``: {id, when, word} ("SEPT.", "Moyen")."""
    # The tag on a photo is small: a long note is shortened there, never in the sentence.
    cards = _cards([then, now], photos,
                   lambda d: f"{d['when'].upper()} · {(d['word'] if len(d['word']) <= 10 else 'Non satisf.').upper()}")
    words = (f"Regarde ton {dive_code} ({gap_label} d’écart) : {then['word']} en {then['when']}, "
             f"{now['word']} en {now['when']}.")
    mail = _Mail(style, f"Salut {recipient_name}")
    mail.picture(
        "hero",
        art.row(style, kicker=f"TON {dive_code}", headline=f"{gap_label.upper()} APRÈS", cards=cards, seed=now["id"])
        if len(cards) == 2 else None,
        words, compare_url)
    mail.button("Voir la différence", compare_url)
    return mail.build(f"Regarde ton {dive_code}, {gap_label} après", f"Salut {recipient_name}", settings_url)


def render_next_session_email(
    *,
    recipient_name: str,
    day_label: str,
    place_label: str,
    going: list[str],
    last_dive: Optional[dict],
    yes_url: str,
    no_url: str,
    calendar_url: str,
    settings_url: str,
    photos: dict[int, bytes],
    style: art.Style = STYLE,
) -> EmailMessage:
    """Two days before: the next session, and who is coming. ``last_dive``: {id, dive_code}."""
    mail = _Mail(style, f"Salut {recipient_name}")
    mail.picture(
        "hero",
        art.feature(style, badge="PROCHAINE SÉANCE", big=day_label.upper(), small=place_label.upper(),
                    photo=photos.get(last_dive["id"]) if last_dive else None,
                    tag=last_dive["dive_code"] if last_dive else "", seed=last_dive["id"] if last_dive else 0),
        f"Prochaine séance {day_label} ({place_label}).", calendar_url)
    if going:
        mail.say(f"{_names(going)} {'vient' if len(set(going)) == 1 else 'viennent'} déjà.")
    mail.pills("Tu viens ?", [("Je viens", yes_url, True), ("Pas dispo", no_url, False)])
    mail.button("Voir le calendrier", calendar_url, primary=False)
    return mail.build(f"Séance {day_label}, tu viens ?", f"Salut {recipient_name}", settings_url)
