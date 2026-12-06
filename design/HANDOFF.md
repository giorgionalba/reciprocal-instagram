# Recíproco design handoff

The [feature specification](../docs/plans/2026-12-04-unfollow-tool-design.md)
defines the app's behavior.

- [Main.dc.html](Main.dc.html) shows the account list.
- [Setup.dc.html](Setup.dc.html) shows the initial connection and import flow.

The files use Claude Design markup such as `<x-dc>`, `<sc-for>`, `<sc-if>`,
and `DCLogic`. Use them as visual references and implement the UI with
Jinja templates and HTMX.

## Design tokens

| Token | Value | Use |
|---|---|---|
| `bg` | `#FAFAFA` | Page background |
| `surface` | `#FFFFFF` | Cards, header, and list |
| `border` | `#DBDBDB` | Card and header borders |
| `divider` | `#EFEFEF` | Row separators, secondary buttons, and progress tracks |
| `text` | `#262626` | Primary text |
| `text-muted` | `#737373` | Secondary text, with a 4.7:1 contrast ratio on white |
| `text-body` | `#525252` | Card paragraphs |
| `primary` | `#0068D6` (hover `#004FA3`) | **Unfollow** and links, with sufficient contrast against white text |
| `success` | `#1A7A35` (dot `#1A8A3A`, background `#EEF7F0`) | Completed actions and connected status |
| `error` | `#B3261E` | Row errors |
| `queued-text` | `#A3195B` | Queued and processing states |
| `warning` | Background `#FFF4E5`, border `#F5C98B`, text `#5C3300`, icon `#8A4B00` | Restriction alert |
| `ring-gradient` | `conic-gradient(from 210deg, #FEDA75, #FA7E1E, #D62976, #962FBF, #4F5BD5, #FEDA75)` | Logo and active avatar rings |
| `bar-gradient` | `linear-gradient(90deg, #FA7E1E, #D62976, #962FBF)` | Progress bars |

**Typography.** Figtree at weights 400, 500, 600, 700, and 800. Use 40 px and
weight 800 for the main heading, 20 px and weight 700 for section headings,
15–16 px for body text, and 13–14 px for metadata. Use 1.08 line height and
`-0.03em` letter spacing for the main heading.

**Radii.** 14 px for cards, 8 px for buttons and inputs, 10 px for the primary
setup action, and 50% for avatars.

**Spacing.** Use a container up to 1,040 px wide, 24 px side padding, 24 px gaps
between sections, and 28 px card padding at desktop widths.

**Touch targets.** Controls are at least 40 px high and the primary setup action
is 48 px high.

Reserve the Instagram gradient for the logo, the rings around queued or
processing avatars, and progress bars.

## Account list

1. **Header.** Show the Recíproco wordmark and ring, the connected username with a green dot, the data source and date, **Upload export**, and **Scan Instagram**.
2. **Alerts and scans.** Show an orange banner with `role="alert"` when the worker stops due to a restriction. For an active scan, use a bordered card with live progress, **Cancel scan**, and text indicating that the queue pauses during the scan. Announce scan updates with `aria-live="polite"`.
3. **Summary.** Show how many accounts do not follow back and the total number followed. The daily panel shows unfollows completed today, queued accounts, and **Pause** or **Resume**. Show a progress bar when a daily limit is configured. If the limit is reached, explain that queued accounts will continue the next day. Selecting **Unfollow** updates the row to **Queued** immediately.
4. **Tabs and finder.** Use **Not following back**, **Kept** with a count, and **History**. Show a dark underline under the active tab. Place search and sorting controls alongside the tabs when space allows.
5. **Rows.** Use a 48 px avatar, a username linked to the profile, a subtitle, and the relevant actions.
6. **Footer.** Explain that account data stays on the computer and the worker handles one account at a time.

| State | Avatar ring | Subtitle | Actions |
|---|---|---|---|
| Pending | Gray | “Following since {month year}” when a date is available | **Keep**, **Unfollow** |
| Queued | Static gradient | “Queued” | **Cancel** |
| Processing | Gradient rotates every 1.4 seconds, with animation disabled for reduced motion | “Unfollowing…” | None |
| Done | Gray with a muted avatar | “Unfollowed” | Green check and **Done** |
| Error | Gray | English error message | **Remove from list** |

## Setup

- Use the heading “See who doesn’t follow you back” and a short privacy note.
- Present two cards. Stack them at narrow widths.
  1. **Connect Instagram.** Explain that sign-in takes place in an Instagram window. After connecting, show a green check and “Connected as @username.”
  2. **Import your Instagram data.** Explain where to request a JSON export of **Followers and following**. Accept a ZIP or individual JSON files in the drop zone. Offer **Scan Instagram** below the upload area and show scan progress in the same card.
- Disable **Review accounts** until an import or scan has produced data.

## Accessibility

- Use native buttons and links.
- Give focused controls a visible 2 px outline with a 2 px offset.
- Mark decorative icons `aria-hidden` and give the search field an accessible label.
- Let the toolbar and row actions wrap. Keep the list usable at 390 px wide.
