# The Teams app package

What a tenant admin uploads so the visitor desk can start a chat with a host. Nothing in
here is a credential.

## What to change before you zip it

1. **`bots[0].botId`** and **`webApplicationInfo`** — replace every
   `REPLACE_WITH_MS_CLIENT_ID` (there are three: the bot id, and the `id` and `resource`
   inside `webApplicationInfo`) with your Entra app registration's Application (client)
   ID. The same value as `MS_CLIENT_ID`. A plain find-and-replace on that string gets all
   three, since `resource` is `api://botid-REPLACE_WITH_MS_CLIENT_ID`.

   `webApplicationInfo` isn't optional here even though this bot has no SSO: it's how
   Microsoft Graph decides the Teams app being installed *belongs to* the app registration
   whose token is calling `POST /users/{id}/teamwork/installedApps`. Without it, the
   `TeamsAppInstallation.ReadWriteSelfForUser.All` permission this project uses (see
   `docs/TEAMS-BOT-SETUP.md`) is refused with `app install 403: Caller is not authorized`
   even with every permission consented — Graph has no way to tell this catalog app is
   "self" for that client ID. `api://botid-<client-id>` is Microsoft's own convention for
   this field when an app doesn't implement Teams SSO; if your app registration's
   **Expose an API** blade already has a custom Application ID URI, use that instead.
2. **`id`** — the manifest's own GUID, and *not* the same thing as the botId. Keep the
   one that ships here, or generate your own with
   `python -c "import uuid; print(uuid.uuid4())"`. Whatever it ends up being must also
   be set as `TEAMS_APP_EXTERNAL_ID` in the API's environment, or the API cannot find
   the published app in the catalog and no chat is ever opened.
3. **`developer`** URLs — point them at something real. Teams rejects a package whose
   privacy and terms URLs do not resolve.
4. **`version`** — bump it (e.g. `1.0.0` → `1.0.1`) any time you change the manifest and
   re-upload. Teams admin centre treats an unchanged version on a re-upload as a no-op.

## Icons

Two PNGs next to `manifest.json`, both required by Teams:

- `color.png` — 192×192, full colour. The app's own favicon: the `tb` mark in white on a
  dark purple plate. A host sees the bot in the same chat list as everything else in their
  day, so it has to be recognisably the product they requested a visit through — which
  means using the favicon rather than a lookalike.
- `outline.png` — 32×32, white on transparent only. A flat-colour icon is rejected.

Both are derived from `frontend/app/apple-icon.png` — the 256px form of the favicon at
`frontend/app/icon.png` — so there is one source of truth for the mark. `color.png` is a
straight resample; `outline.png` keeps only the white pixels of the glyph and drops the
plate, which is why the letterform matches the favicon exactly instead of being re-typeset
in whatever font the build machine happens to have.

To regenerate after the favicon changes:

```python
from PIL import Image
src = Image.open("frontend/app/apple-icon.png").convert("RGBA")
src.resize((192, 192), Image.LANCZOS).save("backend/teams-app/color.png")
r, g, b, a = src.split()
glyph = Image.new("L", src.size, 0)
glyph.putdata([al if (rd > 200 and gr > 200 and bl > 200) else 0
               for rd, gr, bl, al in zip(r.getdata(), g.getdata(), b.getdata(), a.getdata())])
out = Image.new("RGBA", src.size, (255, 255, 255, 0))
out.putalpha(glyph)
out.resize((32, 32), Image.LANCZOS).save("backend/teams-app/outline.png")
```

Teams caches app icons hard. After re-uploading, an existing install may keep showing the
old one for a while — uninstalling and reinstalling the app for your own account is the
fastest way to confirm the new one took. Bumping `version` (below) is what makes the
re-upload count at all.

## Building and uploading

Zip the three files *flat* — the manifest must be at the root of the archive, not inside
a folder:

```bash
cd backend/teams-app && zip ../visitor-desk.zip manifest.json color.png outline.png
```

Then Teams admin centre → Teams apps → Manage apps → Upload new app.

Publishing to the tenant catalog is what makes `TEAMS_APP_EXTERNAL_ID` resolvable.
Sideloading the package into your own Teams client is enough to *test* the cards, but a
sideloaded app is not in the catalog, so the proactive install that opens a chat with a
host who has never used it will not find it.

## The rest of the setup

Azure Bot resource, API permissions and admin consent are in
`docs/TEAMS-BOT-SETUP.md`.
