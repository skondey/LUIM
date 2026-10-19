#!/bin/sh
# Validator (git): repository, commits, branch and clean working tree in /workspace.
CHECKS=""
ALL=true
check() {
  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi
  item=$(printf '{"name":"%s","passed":%s,"message":"%s"}' "$1" "$p" "$3")
  if [ -z "$CHECKS" ]; then CHECKS=$item; else CHECKS="$CHECKS,$item"; fi
}
cd /workspace || { printf '{"passed":false,"checks":[{"name":"workspace","passed":false,"message":"no /workspace"}]}\n'; exit 1; }

if git rev-parse --git-dir >/dev/null 2>&1; then
  check repository true "/workspace is a Git repository"
else
  check repository false "Run git init in /workspace"
fi

if git rev-parse --verify -q HEAD >/dev/null 2>&1; then
  check has_commit true "The repository has at least one commit"
else
  check has_commit false "Make your first commit"
fi

if git ls-files --error-unmatch notes.txt >/dev/null 2>&1; then
  check notes_tracked true "notes.txt is committed"
else
  check notes_tracked false "Add and commit notes.txt"
fi

if git show-ref --verify -q refs/heads/feature; then
  check feature_branch true "Branch feature exists"
else
  check feature_branch false "Create a branch called feature"
fi

if git cat-file -e feature:greeting.txt 2>/dev/null; then
  check greeting_on_feature true "greeting.txt is committed on feature"
else
  check greeting_on_feature false "Commit greeting.txt on the feature branch"
fi

# Untracked files are ignored: HOME is /workspace, so ~/.gitconfig lives here.
if [ -z "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] && git rev-parse --git-dir >/dev/null 2>&1; then
  check clean_tree true "No uncommitted changes"
else
  check clean_tree false "Commit or remove your uncommitted changes"
fi

printf '{"passed":%s,"checks":[%s]}\n' "$ALL" "$CHECKS"
[ "$ALL" = true ]
