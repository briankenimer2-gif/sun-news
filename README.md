# S.U.N. Straight Up News

Brian's personal news site and newsletter, built three times a day (6:05 AM, 11:05 AM and 8:05 PM Eastern) by GitHub Actions, free and with no AI.

* `build.py` reads the feeds, groups headlines about the same event, keeps events confirmed by at least two independent outlets (core topics: any two majors; everything else: a right-leaning outlet plus another major), writes the site files and emails the newsletter.
* `data/feeds.json`: direct outlet feeds and Google News searches (searches marked `follow` come from Brian's LinkedIn and YouTube follows).
* `data/outlets.json`: the outlets that count, with their lean. An outlet not listed here never counts as a source.
* `docs/`: the website (GitHub Pages). Thumbs up/down are saved in your browser and reorder stories within sections.

Run it by hand: Actions tab -> "S.U.N. edition" -> Run workflow.

Secrets needed (Settings -> Secrets and variables -> Actions): `GMAIL_USER` (your Gmail address) and `GMAIL_APP_PASSWORD` (a Google app password).
