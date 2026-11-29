#!/usr/bin/env bash
# Runs the devcontainer stack from the host, with or without an editor attached.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
# Same project name as the Dev Containers extension, so both drive one stack.
PROJECT="${SCOUT_DEV_PROJECT:-$(basename "${ROOT}" | tr '[:upper:]' '[:lower:]')_devcontainer}"
SITE="development.localhost"
# ERPNext's own tests create their companies and fiscal years: they need a site without ours.
ERPNEXT_SITE="erpnext-test.localhost"
BENCH_DIR="/workspace/development/frappe-bench"

usage() {
	cat <<EOF
Usage: ./dev.sh <command>

  up              start the stack; build the bench and site on first run
  test [args]     run-tests, on scout_manager unless args are given
  erpnext-test [args]
                  ERPNext tests on their own site, the fork's banking tests by default
  migrate         migrate the site
  console         Python console on the site
  start           bench start (web, workers, scheduler, asset watcher)
  bench <args>    any other bench command on the site
  stop            stop the containers, keeping data
EOF
}

compose() {
	docker compose -p "${PROJECT}" -f "${ROOT}/.devcontainer/docker-compose.yml" "$@"
}

# Run a command as frappe in the bench container, with a TTY only when there is one.
in_container() {
	local workdir="$1"
	shift
	local tty=()
	[ -t 0 ] && [ -t 1 ] || tty=(-T)
	compose exec "${tty[@]}" -u frappe -w "${workdir}" frappe bash -lc 'exec "$@"' dev.sh "$@"
}

site() {
	in_container "${BENCH_DIR}" bench --site "${SITE}" "$@"
}

create_erpnext_site() {
	in_container "${BENCH_DIR}" test -f "sites/${ERPNEXT_SITE}/site_config.json" && return
	in_container "${BENCH_DIR}" bench new-site --db-root-username=root --db-root-password=123 \
		--mariadb-user-host-login-scope=% --admin-password=admin --install-app=erpnext "${ERPNEXT_SITE}"
	in_container "${BENCH_DIR}" bench --site "${ERPNEXT_SITE}" set-config -p allow_tests 1
}

command="${1:-}"
[ $# -eq 0 ] || shift

case "${command}" in
up)
	mkdir -p "${ROOT}/development/.vscode"
	# --no-recreate leaves a container created by the editor as it is.
	compose up -d --no-recreate
	in_container /workspace bash /workspace/.devcontainer/post-create.sh
	;;
test)
	[ $# -gt 0 ] || set -- --app scout_manager
	site run-tests "$@"
	;;
erpnext-test)
	[ $# -gt 0 ] || set -- --module erpnext.accounts.doctype.bank_reconciliation_tool.test_bank_reconciliation_tool
	create_erpnext_site
	in_container "${BENCH_DIR}" bench --site "${ERPNEXT_SITE}" run-tests "$@"
	;;
migrate) site migrate "$@" ;;
console) site console "$@" ;;
start) in_container "${BENCH_DIR}" bench start "$@" ;;
bench) site "$@" ;;
stop) compose stop ;;
help | -h | --help) usage ;;
*)
	usage >&2
	exit 1
	;;
esac
