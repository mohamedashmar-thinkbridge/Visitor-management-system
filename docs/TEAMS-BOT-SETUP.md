# Setting up the Teams host bot

What has to exist outside this repository before a host can approve a visitor from
Teams. Roughly thirty minutes, and two of the steps need someone with tenant admin
rights.

This is the one-to-one bot. It is a different feature from `TEAMS_WEBHOOK_URL`, which
posts to a shared channel and needs none of this.

## What you already have, and what you don't

The bot reuses the **existing Entra app registration** that Microsoft sign-in uses. It
does not need its own, and it does not need a service account or a password grant.

| | Your existing app registration | Azure Bot resource |
| --- | --- | --- |
| Client id and secret | yes | no, it points at yours |
| Graph API permissions | yes | no |
| Signs users in | yes, already | no |
| Holds the messaging endpoint URL | no such field | **yes, only place** |

An app registration has nowhere to record "deliver button presses to this URL". That is
the entire reason the Bot resource exists. One app registration can be a sign-in client,
an app-only Graph client and a bot identity at the same time.

### The trade you are accepting

That single client secret will unlock sign-in, the visitor desk bot, and directory
reads. If it leaks, the blast radius is wider than it was, and rotating it means
updating both features together. For one internal application that is a normal trade. If
your security review would rather not take it, create a second app registration for the
bot alone and set its values instead. The code is identical either way.

## 1. Add the application permissions

Your current permissions are *delegated* — they act as the signed-in user. The bot needs
three **application** permissions, which act as the app itself. They sit alongside the
existing ones and change nothing about sign-in.

Entra admin centre → App registrations → your app → API permissions → Add a permission →
Microsoft Graph → **Application permissions**:

| Permission | Why |
| --- | --- |
| `User.Read.All` | Turn a host's email address into their Entra id, and a button-presser's Entra id back into an address. The second one is the authorisation check. |
| `TeamsAppInstallation.ReadWriteSelfForUser.All` | Install the app for a host so a chat can be opened with them. Without it the first message to anyone who has never used the app fails. |
| `AppCatalog.Read.All` | Read-only. Find our published app in the tenant catalog by the `externalId` from the manifest, which is the only way to learn the catalog id the install above needs. |

Then **Grant admin consent for your organization**. Nothing works until that button has
been pressed.

Adding a permission and consenting to it are two separate actions, and this is the single
most common place this setup stalls: the blade lists all three as soon as they are added,
so it *looks* finished. It is not until the Status column shows a green tick against each.
Adding requires App Registration rights; consenting requires Global Administrator or
Privileged Role Administrator, so it is often a different person. Verify with a number
rather than a screenshot -- this must return 3:

```bash
SP=$(az ad sp list --filter "appId eq '<your-client-id>'" --query "[0].id" -o tsv)
az rest --method GET   --uri "https://graph.microsoft.com/v1.0/servicePrincipals/$SP/appRoleAssignments"   --query "length(value)"
```

## 2. Create the Azure Bot resource

Azure portal → Create a resource → **Azure Bot**.

- **Type of App**: Single Tenant
- **Creation type**: **Use existing app registration**
- **App ID**: your `MS_CLIENT_ID`
- **App tenant ID**: your `MS_TENANT_ID`

Once created, in that resource:

- **Configuration → Messaging endpoint**: `https://<your-api-host>/teams/messages`
- **Channels → Microsoft Teams**: add it, accept the terms.

The endpoint must be public HTTPS. Teams will not call `localhost`; for development use
a tunnel (`devtunnel`, `ngrok`) and put the tunnel URL here.

### Which host, exactly

**The API's own hostname, not the frontend's.** This is the opposite of `MS_REDIRECT_URI`,
and the difference is worth being explicit about because copying the sign-in pattern here
is the natural mistake.

Sign-in has to go through the frontend because the session is a `SameSite=Lax` cookie and
the browser will not carry it from `<web>` to `<api>` — hence the `/api/*` rewrite. Bot
Connector is a server calling a server. No browser, no cookie, no CORS. Point it straight
at the API and skip the hop; the extra proxy only adds something that has to preserve the
`Authorization` header, which is the control that makes this route safe.

| Deployment | Value |
| --- | --- |
| Azure App Service, per `DEPLOYMENT-AZURE.md` | `https://<api>.azurewebsites.net/teams/messages` |
| Railway / Render (API is its own service) | `https://<api-service-host>/teams/messages` |
| API not publicly reachable at all | `https://<web-host>/api/teams/messages` |
| Local development | `https://<tunnel-id>.devtunnels.ms/teams/messages` |

On Azure, use the **real** default hostname. App Service no longer issues a bare
`<name>.azurewebsites.net`, so yours looks more like
`visitor-api-a1b2c3d4.southindia-01.azurewebsites.net`:

```bash
az webapp show -g $RG -n $API --query defaultHostName -o tsv
```

`ALLOWED_HOSTS` on the API already contains that hostname if you followed the Azure
guide, and the Bot Connector sends it as the `Host` header, so nothing needs changing
there. `CORS_ORIGINS` is irrelevant to this route — no browser is involved.

Check it before you save the value in Azure, because the portal probes the URL when you
press Save and a wrong one fails there:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<api-host>/teams/messages -d '{}'
```

`401` is the correct answer: the route is live and refusing an unsigned request. `400`
means the hostname is missing from `ALLOWED_HOSTS`, `404` means the path is wrong, and a
timeout means the API is not reachable from outside.

## 3. Publish the Teams app package

See `backend/teams-app/README.md` for what to edit and how to zip it. Then Teams admin
centre → Teams apps → Manage apps → Upload new app.

Publishing to the tenant catalog is what makes step 4's `TEAMS_APP_EXTERNAL_ID`
resolvable. Sideloading the package into your own client is enough to *see* the cards,
but a sideloaded app is not in the catalog, so opening a chat with a host who has never
used it will fail.

## 4. Set the one environment variable

```
TEAMS_APP_EXTERNAL_ID=<the "id" field from manifest.json>
```

That is all. `MS_TENANT_ID`, `MS_CLIENT_ID` and `MS_CLIENT_SECRET` are already set.

Note this is the manifest's id, **not** the bot's app id. They are different GUIDs and
swapping them is the most common way to get "no Teams app published with externalId" in
the log.

## 5. Turn it on

Settings → Microsoft Teams → *Message the host directly, with Accept and Reject*. Super
admin only. The screen refuses to pretend the switch is live until step 4 is done.

## What a host sees

A visitor names `someone@yourdomain` on the public form. That person gets a chat from
the bot: the visitor's photograph, their name and company, when they are expected, the
reference, a note box, and **Accept** / **Reject**. Accepting approves the visit outright
— the badge is generated and emailed to the visitor, exactly as if an admin had approved
it on the Requests screen. When the visitor arrives, the check-in notice lands in the
same chat.

The card that was pressed is redrawn as the decision rather than replaced by a
one-liner: the same visitor, the same date and time, tinted green for approved or red for
rejected, and naming who decided it. A host who approves somebody at 9am can still see
who is coming at 3pm by scrolling back, and pressing an old card again redraws the
decision that stands rather than reporting an error.

That redraw is written back to the message itself, not only to the screen of whoever
pressed the button. It has to be: the card a bot returns from a button press is a
per-client redraw, so signing out of Teams and back in used to bring back a request that
had been answered days ago, Accept and Reject and all. The same rewrite runs when the
decision is taken on the Requests screen instead, and it reaches every approver the card
went to — so one admin accepting a visit clears the buttons out of the other three's
chats. A card sent before this release has no message id on record and cannot be
corrected; pressing its buttons is still safe, and answers with the decision that stands.

The photograph rides on a signed storage link that lasts a week, so an old card
eventually loses the face and keeps everything else. The link is only as long-lived as
that; the retention window a super admin sets under Photos is what actually governs how
long the photograph exists at all.

### Typing to the bot

Three commands, in the same one-to-one chat:

| Type | Answer |
|------|--------|
| `/today` | Visitors expected today who named you |
| `/history` | Your last 20 visits, whatever day they were, with what happened to each |
| anything else | The list above |

Both reads are scoped to the person typing, off the same Entra identity Teams asserts for
the buttons — a host sees the visits naming their address plus the ones naming their
account, and never the department queue or the register. A super admin is the one
exception: they get every host's requests and history, each row naming the host, because
that is already what the Requests screen shows them. A department admin is not an
exception and gets their own visits like anybody else. Twenty rows, no paging: the
Requests screen is where a long list belongs. The leading slash is optional, and near
misses (`today`, `/todayvisits`, `recent`) are accepted.

## Who is allowed to press the button

Two controls, both in `backend/app/routers/teams_bot.py`.

**The request really came from Bot Framework.** Every activity carries a token signed by
Bot Framework with your bot's app id as the audience, verified against the published
keys on every call. Without this, `/teams/messages` would be an open "approve any visit"
endpoint.

**The presser is who the request names.** The card payload carries a submission id and a
determined user can forge that, so it is treated as a hint and never as authority. The
identity used is the Entra object id Teams asserts about the signed-in user, which the
sender cannot choose. A host may only decide visits naming their own address; anyone
with an account gets exactly the standing they already have on the Requests screen.

## When it doesn't work

| Symptom in the API log | Cause |
| --- | --- |
| `token 401 ... AADSTS7000215` | Wrong `MS_CLIENT_SECRET`, or it expired. |
| `graph user lookup 403` | `User.Read.All` missing, or admin consent in step 1 was not granted. |
| `graph app catalog 403` | `AppCatalog.Read.All` missing or unconsented. The message names the roles the token *does* carry, which is the quickest way to see what was left out. |
| `no Teams app published with externalId` | Step 3 not done, or `TEAMS_APP_EXTERNAL_ID` holds the bot app id instead of the manifest id. |
| `app install 403` | `TeamsAppInstallation.ReadWriteSelfForUser.All` missing or unconsented, *or* the manifest has no `webApplicationInfo` (or its `id` doesn't match `MS_CLIENT_ID`) — that field is what tells Graph this catalog app belongs to the app registration making the call. See `backend/teams-app/README.md`. The error now names both the client id and the catalog app id it used, which is the fastest way to spot which one is wrong. |
| `conversation create 401` | The Azure Bot resource is not registered against this app id, or the Teams channel was never added. |
| `teams chat: no directory user for ...` | Not a fault. The visitor mistyped the host's address; the email still went. |
| Nothing at all in the log | The switch in Settings is off, or the card never reached the API — check the messaging endpoint in step 2. |

Buttons that render but do nothing when pressed almost always mean the messaging
endpoint is wrong or unreachable: Teams drew the card, and had nowhere to deliver the
press to.
