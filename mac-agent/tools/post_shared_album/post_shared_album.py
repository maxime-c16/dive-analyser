"""Publish a clip using the authenticated iCloud Photos website."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError, expect, sync_playwright

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "session.json"
PHOTOS_URL = "https://www.icloud.com/photos/#/sharedalbums/"
ITEM_COUNT = re.compile(r"^(?:(\d[\d,]*) Items?|No Items)\b")
ASSET_ID = re.compile(r"i,([A-Fa-f0-9-]{36}),\d+/$")
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ROOT / "browsers")


class PublishError(Exception):
    pass


def wait_for_app(page, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for frame in page.frames:
            try:
                control = frame.get_by_role("button", name="Shared Albums", exact=True).first
                if control.is_visible():
                    return frame
            except BrowserError:
                if not frame.is_detached():
                    raise
        page.wait_for_timeout(300)
    raise PublishError("Connexion iCloud absente ou expirée. Relancer avec --login.")


def open_album(frame, album_name):
    shared = frame.get_by_role("treeitem", name=re.compile(r"^Expand item Shared Albums$"))
    if shared.count():
        shared.get_by_role("button", name="Expand item", exact=True).click()
    frame.get_by_role("button", name=album_name, exact=True).click()
    frame.get_by_role("heading", name=album_name, exact=True, level=1).wait_for()


def count_items(frame):
    heading = frame.get_by_role("heading", name=ITEM_COUNT, level=2).inner_text()
    match = ITEM_COUNT.match(heading)
    if not match:
        raise PublishError("Compteur de l’album illisible.")
    return int(match[1].replace(",", "")) if match[1] else 0


def write_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        staging = Path(file.name)
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    try:
        staging.replace(path)
    finally:
        staging.unlink(missing_ok=True)


def asset_route(page, album_route):
    route = urlsplit(page.url).fragment
    match = ASSET_ID.search(route)
    if not route.startswith(album_route) or not match:
        raise PublishError("La fiche vidéo correspond à une autre destination ou son identifiant est absent.")
    return route, match[1]


def verify_filename(frame, stem):
    panel = frame.get_by_role("heading", name="Info", exact=True)
    if not panel.is_visible():
        frame.get_by_role("button", name="Get info about this photo", exact=True).click()
    panel.wait_for()
    expected = re.compile(rf"^{re.escape(stem)}(?:\.[A-Za-z0-9]{{2,5}})?(?:\s|$)")
    # Allow the info sidebar to finish loading before testing the file name.
    try:
        frame.get_by_text(expected).first.wait_for(timeout=4000)
        return True
    except BrowserError:
        return False
    finally:
        frame.get_by_role("button", name="Get info about this photo", exact=True).click()
        panel.wait_for(state="hidden")


def find_uploaded_asset(page, frame, album_route, stem):
    sort = frame.get_by_role("button", name="Change sorting", exact=True)
    sort.click()
    date_added = frame.get_by_role("menuitemradio", name="Date Added", exact=True).get_attribute("aria-checked")
    newest_first = frame.get_by_role("menuitemradio", name="Newest First", exact=True).get_attribute("aria-checked")
    page.keyboard.press("Escape")
    items = frame.locator(".grid-item .PhotoItemView.has-asset:visible")
    items.first.wait_for()
    # With the usual sort, start with the most recently added items. Otherwise
    # inspect both ends of the virtualized grid without changing album settings.
    scroll = frame.locator(".grid-scroll:visible").first
    starts = ("top",) if date_added == "true" and newest_first == "true" else ("top", "bottom")
    seen = set()
    for where in starts:
        scroll.evaluate("(node, end) => node.scrollTop = end === 'top' ? 0 : node.scrollHeight", where)
        page.wait_for_timeout(250)
        for index in range(items.count()):
            if index >= items.count():
                break
            items.nth(index).dblclick()
            frame.get_by_role("button", name="Get info about this photo", exact=True).wait_for()
            route, uuid = asset_route(page, album_route)
            if uuid not in seen and verify_filename(frame, stem):
                return route, uuid
            seen.add(uuid)
            frame.get_by_role("button", name="Navigate back", exact=True).click()
            items.first.wait_for()
    raise PublishError("Vidéo non identifiée dans iCloud. L’envoi précédent ne sera pas répété.")


def comment_field(frame):
    show = frame.get_by_role("button", name="Show Comments", exact=True)
    if show.is_visible():
        show.click()
    frame.get_by_role("heading", name="Comments", exact=True).wait_for()
    return frame.get_by_role("textbox", name="Add a comment…", exact=True)


def matching_comment(frame, comment):
    return frame.get_by_text(comment, exact=True).first


def publish(page, frame, album_name, video, comment):
    with video.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    album_route = urlsplit(page.url).fragment
    if not album_route.startswith("/sc,") or not album_route.endswith("/"):
        raise PublishError("La destination n’est pas une fiche d’album partagé iCloud.")
    receipt_dir = ROOT / "receipts"
    receipt_dir.mkdir(exist_ok=True)
    operation = hashlib.sha256(f"{album_route}\n{digest}".encode()).hexdigest()
    comment_digest = hashlib.sha256(comment.encode()).hexdigest()
    receipt_path = receipt_dir / f"{operation}.json"
    safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "-", video.stem).strip("-") or "clip"
    upload_stem = f"{safe_stem[:80]}-{digest[:16]}"
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
    if receipt is not None:
        if receipt["comment_digest"] != comment_digest:
            raise PublishError("Cette vidéo est déjà associée à un autre commentaire dans cet album.")
        upload_stem = receipt.setdefault("upload_stem", upload_stem)

    if receipt is None:
        before = count_items(frame)
        print(f"{album_name} — {before} élément(s) avant envoi.", flush=True)
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            staged = Path(folder) / (upload_stem + video.suffix)
            try:
                os.link(video, staged)
            except OSError:
                shutil.copyfile(video, staged)
            frame.get_by_role("button", name="Add photos to this album", exact=True).click()
            with page.expect_file_chooser() as chooser:
                frame.get_by_role("menuitem", name="Upload", exact=True).click()
            chooser.value.set_files(staged)
            title = frame.get_by_role("heading", name=f"Upload to “{album_name}”", exact=True)
            dialog = frame.get_by_role("dialog").filter(has=title)
            dialog.wait_for(timeout=45000)
            button = dialog.get_by_role("button", name="Upload", exact=True)
            expect(button).to_be_enabled(timeout=90000)
            receipt = {
                "before": before,
                "comment_digest": comment_digest,
                "upload_stem": upload_stem,
            }
            write_json(receipt_path, receipt)
            button.click()
            print("Téléversement confirmé dans la fenêtre iCloud de l’album.", flush=True)
            deadline = time.monotonic() + 300
            heading = frame.get_by_role("heading", name=ITEM_COUNT, level=2)
            seen = []
            while time.monotonic() < deadline:
                # After an upload iCloud shows a second "N Items" heading next to the
                # album's own count: read them all and wait for a count above `before`.
                try:
                    seen = heading.all_inner_texts()
                except BrowserError:
                    seen = []
                counts = [m[1] for m in (ITEM_COUNT.match(t.strip()) for t in seen) if m]
                if any(int(c.replace(",", "")) > before for c in counts if c):
                    break
                page.wait_for_timeout(1000)
            else:
                raise PublishError(f"iCloud n’a pas confirmé le téléversement dans le délai imparti ({seen}).")

    if "asset" in receipt:
        url = f"https://www.icloud.com/photos/#{receipt['asset']}"
        page.goto(url, wait_until="domcontentloaded")
        frame = wait_for_app(page, 45)
        frame.get_by_role("button", name="Get info about this photo", exact=True).wait_for()
        route, uuid = asset_route(page, album_route)
        if route != receipt["asset"] or not verify_filename(frame, upload_stem):
            raise PublishError("La vidéo du reçu n’a pas pu être confirmée.")
    else:
        for attempt in range(3):
            try:
                route, uuid = find_uploaded_asset(page, frame, album_route, upload_stem)
                break
            except (BrowserError, PublishError):
                # Right after an upload the album grid re-renders and iCloud may still be
                # processing the video: reload the album and look again before giving up.
                if attempt == 2:
                    raise
                page.wait_for_timeout(5000)
                page.goto(PHOTOS_URL, wait_until="domcontentloaded", timeout=45000)
                frame = wait_for_app(page, 45)
                open_album(frame, album_name)
        receipt["asset"] = route
        write_json(receipt_path, receipt)

    field = comment_field(frame)
    matching = matching_comment(frame, comment)
    try:
        # Comments load after the viewer; give an earlier submission time to show up.
        matching.wait_for(timeout=10000 if receipt.get("comment_submitted") else 3000)
        present = True
    except BrowserError:
        present = False
    if not present:
        # Absent after a reload: an earlier attempt never reached iCloud, so send it now.
        field.fill(comment)
        expect(field).to_have_value(comment)
        send = frame.get_by_role("button", name="Send", exact=True)
        expect(send).to_be_enabled()
        receipt["comment_submitted"] = True
        write_json(receipt_path, receipt)
        send.click()
    matching.wait_for(timeout=20000)
    page.reload(wait_until="domcontentloaded")
    frame = wait_for_app(page, 45)
    frame.get_by_role("button", name="Get info about this photo", exact=True).wait_for()
    if asset_route(page, album_route)[1] != uuid:
        raise PublishError("La vérification a rouvert une autre vidéo.")
    comment_field(frame)
    matching = matching_comment(frame, comment)
    matching.wait_for(timeout=20000)
    if matching.text_content() != comment:
        raise PublishError("Le commentaire enregistré diffère du fichier.")
    receipt["comment_submitted"] = True
    receipt["verified"] = True
    write_json(receipt_path, receipt)

    frame.get_by_role("button", name="Navigate back", exact=True).click()
    frame.get_by_role("heading", name=album_name, exact=True, level=1).wait_for()
    print(f"{album_name} — {count_items(frame)} élément(s), vidéo {uuid}, commentaire vérifié.", flush=True)


def run(args):
    with sync_playwright() as playwright:
        if not args.login and not STATE_PATH.exists():
            raise PublishError("Connexion iCloud manquante. Relancer avec --login.")
        browser = playwright.chromium.launch(
            channel="chromium",
            headless=not args.login,
            chromium_sandbox=True,
        )
        try:
            context = browser.new_context(
                storage_state=None if args.login else str(STATE_PATH),
                locale="en-US",
                viewport={"width": 1440, "height": 1000},
            )
            context.set_default_timeout(12000)
            page = context.new_page()
            page.goto(PHOTOS_URL, wait_until="domcontentloaded", timeout=45000)
            if args.login:
                print("Connectez-vous une fois à iCloud dans la fenêtre Chrome du Mac média.", flush=True)
                sign_in = page.get_by_role("button", name="Sign In", exact=True)
                try:
                    sign_in.click(timeout=10000)
                except BrowserError:
                    pass
            frame = wait_for_app(page, timeout=360 if args.login else 45)
            write_json(STATE_PATH, context.storage_state(indexed_db=True))
            if args.login:
                print("Session iCloud Photos enregistrée dans le profil dédié.", flush=True)
            elif args.check:
                open_album(frame, args.check)
                print(f"{args.check} — {count_items(frame)} élément(s).", flush=True)
            else:
                video, text_file, album_name = args.post
                video = Path(video).resolve(strict=True)
                if not video.is_file() or video.stat().st_size == 0:
                    raise PublishError("Le fichier vidéo est vide ou inaccessible.")
                comment = Path(text_file).read_text(encoding="utf-8").rstrip("\n")
                if not comment.strip():
                    raise PublishError("Le commentaire est vide.")
                open_album(frame, album_name)
                publish(page, frame, album_name, video, comment)
                write_json(STATE_PATH, context.storage_state(indexed_db=True))
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="ouvrir la connexion iCloud interactive")
    mode.add_argument("--check", metavar="ALBUM", help="vérifier l’accès à l’album sans écrire")
    parser.add_argument("post", nargs="*", metavar="ARGUMENT")
    args = parser.parse_args()
    expected = 0 if args.login or args.check else 3
    if len(args.post) != expected:
        parser.error("attendu : <video> <comment_file> <album name>, --login ou --check ALBUM")
    with (ROOT / "browser.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PublishError("Une autre commande utilise la session iCloud.") from exc
        run(args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, PublishError, UnicodeError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (AssertionError, BrowserError) as exc:
        action = str(exc).split(":", 1)[0].splitlines()[0]
        print(f"Échec de vérification ou de commande Web iCloud ({action}).", file=sys.stderr)
        sys.exit(1)
