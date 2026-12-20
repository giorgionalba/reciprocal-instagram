# Recíproco

Recíproco is a local app that shows which Instagram accounts you follow that don’t follow you back. Search the list, keep following the accounts you want, and queue selected accounts to unfollow. The interface is in English.

## Get started

Install Python 3.12 and [uv](https://docs.astral.sh/uv/getting-started/installation/), then run these commands from the repository root.

```sh
uv sync
uv run playwright install chromium
uv run app
```

Open <http://localhost:8000>.

1. Upload your [Instagram JSON export](#download-your-instagram-json-export) or choose **Scan Instagram**. To scan or unfollow, select **Connect Instagram** and sign in directly in the Chromium window.
2. Select **Review accounts**. Use **Keep** to set an account aside or **Unfollow** to add it to the queue.
3. Use **Cancel** to remove a waiting account from the queue. **Queue all** pauses the queue so you can review it before selecting **Resume**.

Your Instagram session and account data stay on your computer. The session is saved in `browser-profile/`, so don’t share that folder; select **Disconnect** to delete it. Automated actions can trigger Instagram restrictions. [Instagram Terms of Use](https://help.instagram.com/581066165581870)

## Download your Instagram JSON export

1. In the Instagram app, open your profile, tap **☰**, then go to **Accounts Center → Your information and permissions → Export your information**. [Open Accounts Center](https://accountscenter.instagram.com/info_and_permissions/dyi/)
2. Select **Create export**, choose your Instagram profile, and select **Export to device**.
3. Under **Customize information**, clear the other categories and select only **Followers and following**. Set **Date range** to **All time** and **Format** to **JSON**, then select **Start export**.
4. When Instagram notifies you that the export is ready, download the ZIP and upload it to Recíproco. If you already extracted it, upload `following.json` and every followers file (`followers_1.json`, `followers_2.json`, and so on) together.

## Project docs

- [Architecture and trade-offs](docs/architecture.md)
- [Feature specification](docs/plans/2026-12-04-unfollow-tool-design.md)
- [Runtime settings](src/reciprocal/config.py)
- [Design handoff](design/HANDOFF.md)

Run `uv run pytest` to test the app with simulated Instagram.

## License

Recíproco is available under the [MIT License](LICENSE). Third-party license notices are included with the bundled assets.
