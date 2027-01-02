# Hosting the demo for free

The live demo runs on [Render](https://render.com), with its database on [Neon](https://neon.com). A front page on GitHub Pages loads at once and wakes it. The only cost is the AI calls, about $0.002 per analysis.

Everything in the demo is made up or temporary. **Never run a real group's poll on it:** the host's logs may record private links (app spec §14).

Do the steps in order. Put secrets only where a step says to, never in the repository.

## 1. OpenAI

1. Create a **separate API key** for the demo, so you can turn it off on its own.
2. Set a low monthly limit for it. The demo allows 100 analyses a day, so the most it should cost is about $6 a month.

## 2. Neon (database)

1. Create a project in the AWS region **US West (Oregon)**, the same place as the app.
2. Copy the connection string with **Connection pooling turned off**. Its address has no `-pooler` in it. The app refuses the pooled one.

## 3. Render (app)

The code must be on `main` first.

1. Choose **New → Blueprint** and connect this repository. Render reads `render.yaml`.
2. Enter the two values it asks for:
   - `FAIRTAKE_DATABASE_URL`: the Neon connection string
   - `OPENAI_API_KEY`: the demo's key
3. Check that the plan says **Free**, then create it. If Render asks for a card, you can stop here; nothing else depends on it yet.
4. Wait for the deploy, then open the address Render shows, such as `https://fairtake-demo.onrender.com`.

Later merges to `main` deploy by themselves once the tests pass.

## 4. GitHub Pages (front page)

In the repository's settings:

1. **Pages → Source:** choose **GitHub Actions**.
2. **Secrets and variables → Actions → Variables:** add `DEMO_URL` with the Render address.
3. In the **Actions** tab, run **front page**. The site appears at `https://jingeorge.github.io/Fairtake/`. This is the address to give people.

## 5. Check it

- Open the front page on a phone. Within a minute or two it should say the demo is ready.
- Open a workspace and analyse the pets poll.
- **Check that visitors are counted apart.** Each visitor may open 5 workspaces an hour. In private windows, open 5 on your home connection, until a sixth is refused. Then try on your phone with Wi-Fi off: it should still work. If it is refused too, Render isn't passing on visitors' addresses as expected, and everyone shares one limit. Raise `workspaces_per_hour` in `config.yaml` until that is fixed.

## Good to know

- The app sleeps after 15 minutes without visitors, and takes a minute or two to wake. The app itself needs about 35 seconds of that.
- Don't use a service that keeps it awake: that would use up Neon's free hours.
- Expired workspaces are deleted the next time the app is awake.
- Changing `FAIRTAKE_MASTER_KEY` makes existing workspaces unreadable. They are gone within a day anyway.
- **To switch the demo off,** suspend the service in Render and turn off its OpenAI key.
