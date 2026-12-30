"""Name the release to try and the one before it, or nothing when none is new."""
from __future__ import annotations

import json
import os
import re
import subprocess


def number(tag):
    return tuple(map(int, tag[1:].split('.')))


def pair(releases, asked='', since=''):
    """Return (new, old). `since` is the start of the run that may have published."""
    found = {row['tag_name']: row for row in releases
             if re.fullmatch(r'v\d+\.\d+\.\d+', row['tag_name']) and not row['draft'] and not row['prerelease']}
    order = sorted(found, key=number)
    new = asked or order[-1]
    if new not in found:
        raise SystemExit(f'{new} is not a published release')
    if order.index(new) == 0:
        raise SystemExit(f'No release before {new} to update from')
    # GitHub writes both times in the same UTC format, so text order is time order.
    if not asked and since and found[new]['published_at'] < since:
        return None
    return new, order[order.index(new) - 1]


def main():
    releases = json.loads(subprocess.check_output(
        ['gh', 'api', f"repos/{os.environ['REPOSITORY']}/releases?per_page=100"], text=True))
    result = pair(releases, os.environ.get('ASKED', ''), os.environ.get('PUBLISHED_SINCE', ''))
    print('Trying %s, updated from %s' % result if result else 'Nothing new was published')
    if result:
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as out:
            out.write('new=%s\nold=%s\n' % result)


if __name__ == '__main__':
    main()
