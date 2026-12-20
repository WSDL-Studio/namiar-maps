# Contributor instructions

## Language rules for every change

- Use English for new or edited identifiers, comments, KDoc, test names, scripts, workflow and step names, diagnostic prose, commit messages, PR titles and PR descriptions.
- When editing any part of an existing comment or KDoc, rewrite the complete comment or paragraph in English. Keep unrelated legacy text unchanged. Do not mix languages within a comment.
- Keep the conversation with the owner in Polish. Preserve the language of user-facing copy, localized resources, documentation, place names, quoted source data and test fixtures. Preserve public identifiers and serialized keys.
- Before committing, run `python3 -I .github/check_english.py --staged` and review the staged diff. Use `py -3` instead of `python3` on Windows if needed. Before submitting a PR, review the entire branch diff against the target branch. Check added lines for Polish prose, including words without diacritics. Ignore removed lines and unchanged context. Fix violations and mention any intentional exceptions in the PR. The automated check only detects common Polish patterns. A green check still requires a manual language review.
