#!/bin/bash
# Build Frappe's frontend assets once and let the installer commit the result.
#
# The bundled image ships prebuilt hashed files but an empty assets.json and no
# RTL bundles. Frappe then emits root-relative URLs such as
# /rtl_login.bundle.css, which 404 and leave the desk and login pages unstyled.
# Running `bench build` produces assets.json, assets-rtl.json and dist/css-rtl.

set -euo pipefail

cd /home/frappe/frappe-bench

# bench resolves apps from sites/apps.txt. Rebuild it from the app directories
# so this works before the configurator service has run.
{
    echo "frappe"
    for dir in apps/*/; do
        app="$(basename "$dir")"
        if [ "$app" != "frappe" ] && [ -f "apps/$app/$app/hooks.py" ]; then
            echo "$app"
        fi
    done
} > sites/apps.txt

rm -rf sites/assets
ln -sfn /home/frappe/frappe-bench/assets sites/assets

bench build --production --force

test -s sites/assets/assets.json
test -s sites/assets/assets-rtl.json

echo "Diva Store: frontend assets built."
