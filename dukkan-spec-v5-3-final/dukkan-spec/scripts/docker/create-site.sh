#!/bin/bash
# Create the Dukkan site on first start (PROD-05).
#
# Every step is guarded so a resumed install continues instead of failing on an
# existing site or app. The site is left with setup_complete=0 on a fresh
# install; the owner finishes it through /dukkan-setup, which creates the
# Company with the real abbreviation and then queues the full configuration.
# `prepare_first_run` is idempotent: on an already configured site it keeps
# setup_complete=1 and the stored status (DEC-164 — resetting them reopened
# the wizard after every reboot).

set -euo pipefail

cd /home/frappe/frappe-bench

SITE="dukkan.local"

# `bench new-site` rewrites sites/apps.txt with only the apps it installed, but
# bench resolves app imports from that file. Put every Dukkan app back before
# installing the rest, otherwise `bench install-app dukkan_guard` fails with
# "No module named 'dukkan_guard'".
write_apps_txt() {
    local app
    echo "frappe"
    for dir in apps/*/; do
        app="$(basename "$dir")"
        if [ "$app" != "frappe" ] && [ -f "apps/$app/$app/hooks.py" ]; then
            echo "$app"
        fi
    done
    return 0
}

if [ ! -d "sites/$SITE" ]; then
    bench new-site "$SITE" \
        --mariadb-user-host-login-scope='%' \
        --admin-password "$ADMIN_PASSWORD" \
        --db-root-username root \
        --db-root-password "$DB_ROOT_PASSWORD" \
        --install-app erpnext
fi

write_apps_txt > sites/apps.txt

for app in dukkan_guard dukkan_desk custom_reports pos_next; do
    if ! bench --site "$SITE" list-apps | grep -qx "$app"; then
        bench --site "$SITE" install-app "$app"
    fi
done

# Installing an app does not sync its doctypes on Frappe 16. A fresh install
# would miss new singles such as "Dukkan License" (LIC-01), and an existing site
# would not pick up an update. `migrate` is idempotent, so it runs every time.
bench --site "$SITE" migrate

bench --site "$SITE" execute dukkan_guard.setup.ensure_api_credentials
bench --site "$SITE" execute dukkan_guard.setup.prepare_first_run

echo "Dukkan: site $SITE is ready for the setup wizard."
