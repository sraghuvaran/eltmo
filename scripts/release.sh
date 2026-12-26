#!/usr/bin/env bash
# Cut an Eltmo release: check the version, changelog and chart agree, run the upgrade-safety tests,
# tag the commit v<version>, and build the image tagged with that version. No GitHub Actions involved.
#
#   scripts/release.sh                 check and tag locally (version comes from backend/app/version.py)
#   scripts/release.sh --push          also push the tag
#   scripts/release.sh --image REPO    also build REPO:<version> (and REPO:latest) and push them
#
# To bump first: edit VERSION in backend/app/version.py, add a section to CHANGELOG.md (with
# "Flags: needs-migration" if you added a migration, "breaking" if something users rely on changes),
# set appVersion and version in deploy/helm/eltmo/Chart.yaml, and commit with [skip ci].
set -euo pipefail
cd "$(dirname "$0")/.."
PUSH=0; IMAGE=""
while [ $# -gt 0 ]; do case $1 in --push) PUSH=1; shift;; --image) IMAGE=$2; shift 2;; *) echo "unknown option $1" >&2; exit 2;; esac; done
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' backend/app/version.py)
[ -n "$VERSION" ] || { echo "cannot read VERSION" >&2; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "working tree is not clean" >&2; exit 1; }
git rev-parse "v$VERSION" >/dev/null 2>&1 && { echo "tag v$VERSION already exists; bump the version" >&2; exit 1; }
(cd backend && python -m pytest -q tests/test_release.py tests/test_migrations.py)
git tag -a "v$VERSION" -m "Eltmo $VERSION"
echo "tagged v$VERSION"
[ "$PUSH" = 1 ] && git push origin "v$VERSION"
if [ -n "$IMAGE" ]; then
  docker build --build-arg ELTMO_COMMIT="$(git rev-parse HEAD)" -t "$IMAGE:$VERSION" -t "$IMAGE:latest" .
  docker push "$IMAGE:$VERSION"; docker push "$IMAGE:latest"
fi
