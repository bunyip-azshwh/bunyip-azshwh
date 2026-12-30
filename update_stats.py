# update_stats.py — auto-update Neofetch stats in dark_mode.svg and light_mode.svg (stdlib only)
from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

USERNAME = os.environ.get("GH_USERNAME", "bunyip-azshwh")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
WIDTH_CHARS = 62
SVG_FILES = ("dark_mode.svg", "light_mode.svg")
TRANSIENT_HTTP_CODES = {500, 502, 503, 504}


def api_get(url: str) -> tuple[object, dict[str, str]]:
    headers = {
        "User-Agent": f"{USERNAME}-profile-stats",
        "Accept": "application/vnd.github+json",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return data, hdrs
        except urllib.error.HTTPError as exc:
            if exc.code in TRANSIENT_HTTP_CODES and attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise
    raise RuntimeError("GitHub API request exhausted retries")


def api_graphql(query: str, variables: dict[str, object]) -> dict[str, object]:
    headers = {
        "User-Agent": f"{USERNAME}-profile-stats",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {TOKEN}",
    }
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request("https://api.github.com/graphql", data=body, headers=headers, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            if not isinstance(payload, dict):
                raise RuntimeError("Invalid GraphQL response")
            if payload.get("errors"):
                raise RuntimeError("GraphQL query returned errors")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise RuntimeError("GraphQL response missing data")
            return data
        except urllib.error.HTTPError as exc:
            if exc.code in TRANSIENT_HTTP_CODES and attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < 2:
                time.sleep(attempt + 1)
                continue
            raise
    raise RuntimeError("GitHub GraphQL request exhausted retries")


def fetch_graphql_commits(fallback_year: int) -> int | None:
    if not TOKEN:
        return None
    years_query = (
        "query($login: String!) {"
        "  user(login: $login) {"
        "    contributionsCollection { contributionYears }"
        "  }"
        "}"
    )
    year_query = (
        "query($login: String!, $from: DateTime!, $to: DateTime!) {"
        "  user(login: $login) {"
        "    contributionsCollection(from: $from, to: $to) {"
        "      totalCommitContributions"
        "    }"
        "  }"
        "}"
    )
    try:
        years_data = api_graphql(years_query, {"login": USERNAME})
        user_node = years_data.get("user")
        if not isinstance(user_node, dict):
            return None
        raw_years = user_node.get("contributionsCollection", {}).get("contributionYears", [])
        years = [int(y) for y in raw_years] if isinstance(raw_years, list) and raw_years else [fallback_year]
        total_commits = 0
        for year in years:
            data = api_graphql(
                year_query,
                {
                    "login": USERNAME,
                    "from": f"{year}-01-01T00:00:00Z",
                    "to": f"{year}-12-31T23:59:59Z",
                },
            )
            cc = data.get("user", {}).get("contributionsCollection", {})
            total_commits += int(cc.get("totalCommitContributions", 0))
        return total_commits
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, RuntimeError):
        print("Warning: GraphQL commit query unavailable; using REST commit count")
        return None


def count_repo_commits(full_name: str, author: str, is_private: bool = False) -> int:
    label = "<private-repo>" if is_private else full_name
    total = 0
    page = 1
    while page <= 100:
        url = f"https://api.github.com/repos/{full_name}/commits?author={author}&per_page=100&page={page}"
        try:
            data, _ = api_get(url)
        except urllib.error.HTTPError as exc:
            if exc.code == 409:  # empty repo
                return 0
            if exc.code in (403, 404):
                print(f"Warning: skipped commits for {label} (HTTP {exc.code})")
                return 0
            raise RuntimeError(f"Failed fetching commits for {label} (HTTP {exc.code})") from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError(f"Failed fetching commits for {label} (network error)") from None
        if not isinstance(data, list) or not data:
            break
        total += len(data)
        if len(data) < 100:
            break
        page += 1
    return total


def fetch_owned_repos(use_private: bool) -> list[dict[str, object]]:
    endpoint = (
        "https://api.github.com/user/repos?affiliation=owner&visibility=all&per_page=100"
        if use_private
        else f"https://api.github.com/users/{USERNAME}/repos?type=owner&per_page=100"
    )
    all_repos: list[dict[str, object]] = []
    page = 1
    while True:
        repos, _ = api_get(f"{endpoint}&page={page}")
        if not isinstance(repos, list) or not repos:
            break
        all_repos.extend(repos)
        if len(repos) < 100:
            break
        page += 1
    return all_repos


def fetch_stats() -> dict[str, object]:
    use_private = False
    user: dict[str, object] | None = None
    if TOKEN:
        try:
            me, _ = api_get("https://api.github.com/user")
            if isinstance(me, dict) and str(me.get("login", "")).lower() == USERNAME.lower():
                user = me
                use_private = True
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise

    if user is None:
        raw_user, _ = api_get(f"https://api.github.com/users/{USERNAME}")
        user = raw_user if isinstance(raw_user, dict) else {}

    followers = int(user["followers"])
    following = int(user["following"])
    created_str = str(user["created_at"])[:10]
    created_date = dt.date.fromisoformat(created_str)

    # Try private+public repo list when a user PAT is active; fall back cleanly to public-only
    repos_list: list[dict[str, object]]
    if use_private:
        try:
            repos_list = fetch_owned_repos(use_private=True)
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise
            print(f"Warning: /user/repos returned HTTP {exc.code}; falling back to public-only")
            use_private = False
            repos_list = fetch_owned_repos(use_private=False)
    else:
        repos_list = fetch_owned_repos(use_private=False)

    total_repos = len(repos_list) if use_private else int(user["public_repos"])

    stars = 0
    rest_commits = 0
    for repo in repos_list:
        if repo.get("fork"):
            continue
        stars += int(repo.get("stargazers_count", 0))
        rest_commits += count_repo_commits(
            str(repo["full_name"]),
            USERNAME,
            is_private=bool(repo.get("private")),
        )

    # Compute uptime in UTC+07:00 so it matches the Hanoi profile timezone
    tz_hn = dt.timezone(dt.timedelta(hours=7))
    today_hn = dt.datetime.now(tz_hn).date()
    days = max(1, (today_hn - created_date).days + 1)

    gql_commits = fetch_graphql_commits(today_hn.year)
    if gql_commits is not None:
        commits = max(rest_commits, gql_commits)
        commits_source = "graphql+rest"
    else:
        commits = rest_commits
        commits_source = "rest"

    return {
        "mode": "private+public" if use_private else "public-only",
        "commits_source": commits_source,
        "repos": total_repos,
        "stars": stars,
        "followers": followers,
        "following": following,
        "commits": commits,
        "created": created_str,
        "days": days,
        "year": today_hn.year,
    }


def fmt_num(n: int) -> str:
    return f"{n:,}"


def build_lines(stats: dict[str, object]) -> dict[str, str]:
    repos_s = fmt_num(int(stats["repos"]))
    stars_s = fmt_num(int(stats["stars"]))
    foll_s = fmt_num(int(stats["followers"]))
    fing_s = fmt_num(int(stats["following"]))
    commits_s = fmt_num(int(stats["commits"]))
    days_n = int(stats["days"])
    day_label = f"day {days_n:02d}" if days_n < 100 else f"{days_n:,} days"
    uptime_val = f"{day_label} (joined {stats['created']})"
    year_s = str(stats["year"])

    # y=270: Uptime
    key_u = "Uptime"
    dots_u = "." * max(2, WIDTH_CHARS - (2 + len(key_u) + 1 + 2 + len(uptime_val)))
    line_270 = (
        f'<tspan x="414" y="270"><tspan class="cc">. </tspan>'
        f'<tspan class="key">{key_u}</tspan>:'
        f'<tspan class="cc"> {dots_u} </tspan>'
        f'<tspan class="value">{html.escape(uptime_val)}</tspan></tspan>'
    )

    # Lock middle pipe `|` at exact column 29 across all 3 rows and flush right margin at 62
    pipe_col = 29

    def two_col(y: int, lk: str, lv: str, rk: str, rv_plain: str, rv_svg: str) -> str:
        left_prefix = f". {lk}: "
        left_dots = "." * max(2, pipe_col - (len(left_prefix) + 1 + len(lv) + 1))
        left_len = len(left_prefix) + len(left_dots) + 1 + len(lv)
        right_prefix = f" | {rk}: "
        right_dots = "." * max(2, WIDTH_CHARS - (left_len + len(right_prefix) + 1 + len(rv_plain)))
        return (
            f'<tspan x="414" y="{y}"><tspan class="cc">. </tspan>'
            f'<tspan class="key">{lk}</tspan>:<tspan class="cc"> {left_dots} </tspan>'
            f'<tspan class="value">{html.escape(lv)}</tspan> | '
            f'<tspan class="key">{rk}</tspan>:<tspan class="cc"> {right_dots} </tspan>'
            f'{rv_svg}</tspan>'
        )

    line_470 = two_col(470, "Repos", repos_s, "Stars", stars_s, f'<tspan class="value">{html.escape(stars_s)}</tspan>')
    line_490 = two_col(490, "Commits", commits_s, "Followers", foll_s, f'<tspan class="value">{html.escape(foll_s)}</tspan>')
    status_plain = f"online ({year_s})"
    status_svg = f'<tspan class="addColor">online</tspan> (<tspan class="key">{year_s}</tspan>)'
    line_510 = two_col(510, "Following", fing_s, "Status", status_plain, status_svg)

    return {
        "270": line_270,
        "470": line_470,
        "490": line_490,
        "510": line_510,
    }


def update_svg(path: Path, lines: dict[str, str]) -> bool:
    orig = path.read_text(encoding="utf-8")
    updated = orig
    for y, new_line in lines.items():
        pattern = re.compile(rf'^<tspan x="414" y="{y}">.*?</tspan>$', re.M)
        if not pattern.search(updated):
            raise RuntimeError(f"Row y={y} not found in {path.name}")
        updated = pattern.sub(lambda _m, rep=new_line: rep, updated, count=1)

    ET.fromstring(updated)  # strict XML check before touching disk
    if updated == orig:
        return False
    path.write_text(updated, encoding="utf-8")
    return True


def main() -> None:
    stats = fetch_stats()
    print("Fetched stats:", json.dumps(stats))
    lines = build_lines(stats)
    changed = False
    for name in SVG_FILES:
        p = Path(name)
        if update_svg(p, lines):
            print(f"Updated {name}")
            changed = True
        else:
            print(f"No change in {name}")
    if not changed:
        print("SVGs already up to date.")


if __name__ == "__main__":
    main()
