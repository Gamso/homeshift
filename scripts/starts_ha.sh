#!/bin/bash
set -e
set -x

cd "$(dirname "$0")/.."
pwd

# Create config dir if not present
if [[ ! -d "${PWD}/config" ]]; then
    mkdir -p "${PWD}/config"
    # Add defaults configuration
    hass --config "${PWD}/config" --script ensure_config
fi

echo ""
echo "🔗 Setting up configuration files..."

# Overwrite configuration.yaml if provided
if [ -f ${PWD}/.devcontainer/configuration.yaml ]; then
    rm -f ${PWD}/config/configuration.yaml
    ln -s ${PWD}/.devcontainer/configuration.yaml ${PWD}/config/configuration.yaml
	echo "   ✅ Configuration linked"
fi

# Link ui-lovelace.yaml for dashboard
if [ -f ${PWD}/.devcontainer/ui-lovelace.yaml ]; then
    rm -f ${PWD}/config/ui-lovelace.yaml
    ln -s ${PWD}/.devcontainer/ui-lovelace.yaml ${PWD}/config/ui-lovelace.yaml
	echo "   ✅ Lovelace dashboard linked"
fi

# Merge calendars configuration if present
if [ -f ${PWD}/.devcontainer/calendars.yaml ]; then
	python3 << PYTHON_SCRIPT
import json
import yaml
from datetime import datetime, timezone
import os
import secrets

devcontainer_path = "${PWD}/.devcontainer/calendars.yaml"
config_entries_path = "${PWD}/config/.storage/core.config_entries"

def generate_entry_id():
    """Generate a unique entry_id similar to Home Assistant format"""
    return secrets.token_urlsafe(20).upper().replace('-', '').replace('_', '')[:26]

# Load calendar configuration from .devcontainer
with open(devcontainer_path, 'r') as f:
    calendars_config = yaml.safe_load(f)

if calendars_config:
    # Load or create core.config_entries
    if os.path.exists(config_entries_path):
        with open(config_entries_path, 'r') as f:
            config_entries = json.load(f)
    else:
        config_entries = {
            "version": 1,
            "minor_version": 5,
            "key": "core.config_entries",
            "data": {"entries": []}
        }

    now = datetime.now(timezone.utc).isoformat()
    added_count = 0

    # Add calendar entries
    if 'calendars' in calendars_config:
        # Check existing calendars by storage_key
        existing_storage_keys = {e['data'].get('storage_key') for e in config_entries['data']['entries']
                                if e.get('domain') == 'local_calendar' and 'storage_key' in e.get('data', {})}

        for cal in calendars_config['calendars']:
            if cal.get('storage_key') not in existing_storage_keys:
                entry = {
                    "created_at": now,
                    "data": {
                        "calendar_name": cal['calendar_name'],
                        "import": cal.get('import', 'import_ics_file'),
                        "storage_key": cal['storage_key']
                    },
                    "disabled_by": None,
                    "discovery_keys": {},
                    "domain": "local_calendar",
                    "entry_id": generate_entry_id(),
                    "minor_version": 1,
                    "modified_at": now,
                    "options": {},
                    "pref_disable_new_entities": False,
                    "pref_disable_polling": False,
                    "source": "user",
                    "subentries": [],
                    "title": cal['title'],
                    "unique_id": None,
                    "version": 1
                }
                config_entries['data']['entries'].append(entry)
                added_count += 1
                print(f"   ✓ {cal['title']} calendar added")

    # Add other integrations (like ha-chauffage)
    if 'integrations' in calendars_config:
        existing_domains = {(e.get('domain'), e.get('unique_id')) for e in config_entries['data']['entries']}

        for integration in calendars_config['integrations']:
            domain = integration.get('domain')
            unique_id = integration.get('unique_id')

            if (domain, unique_id) not in existing_domains:
                entry = {
                    "created_at": now,
                    "data": integration.get('data', {}),
                    "disabled_by": None,
                    "discovery_keys": {},
                    "domain": domain,
                    "entry_id": generate_entry_id(),
                    "minor_version": 1,
                    "modified_at": now,
                    "options": {},
                    "pref_disable_new_entities": False,
                    "pref_disable_polling": False,
                    "source": "user",
                    "subentries": [],
                    "title": integration['title'],
                    "unique_id": unique_id,
                    "version": integration.get('version', 1)
                }
                config_entries['data']['entries'].append(entry)
                added_count += 1
                print(f"   ✓ {integration['title']} integration added")

    if added_count > 0:
        # Save updated config (a fresh config/ has no .storage yet)
        os.makedirs(os.path.dirname(config_entries_path), exist_ok=True)
        with open(config_entries_path, 'w') as f:
            json.dump(config_entries, f, indent=2)
        print(f"   ✅ {added_count} integration(s) configured")
    else:
        print("   ℹ️  All integrations already exist")
PYTHON_SCRIPT
	echo "   ✅ Integrations merged"
fi

# Link automations from .devcontainer
if [ -d ${PWD}/.devcontainer/automations ]; then
	# Create automations directory if it doesn't exist
	mkdir -p ${PWD}/config/automations

	# Link each automation file
	for automation_file in ${PWD}/.devcontainer/automations/*.yaml; do
		if [ -f "$automation_file" ]; then
			filename=$(basename "$automation_file")
			rm -f ${PWD}/config/automations/"$filename"
			ln -s "$automation_file" ${PWD}/config/automations/"$filename"
		fi
	done
	echo "   ✅ Automations linked"
fi

# Dev-only custom_components
if [ ! -d ${PWD}/config/custom_components ]; then
    mkdir -p ${PWD}/config/custom_components
fi

# Downloads are pinned by version AND checked against a SHA-256: a release
# asset can be replaced after its tag was published, and these files end up
# executed inside Home Assistant (Python) or the browser (JS).
# verify_sha256 <file> <expected sha256 or empty>
verify_sha256() {
    local file="$1" expected="$2" actual
    actual="$(sha256sum "$file" | cut -d' ' -f1)"
    if [ -z "$expected" ]; then
        echo "   ⚠️  No checksum pinned for $(basename "$file") — got sha256 ${actual}"
        echo "      Check it against the release and pin it in scripts/starts_ha.sh"
        return 0
    fi
    if [ "$actual" != "$expected" ]; then
        echo "   ❌ Checksum mismatch for $(basename "$file"): expected ${expected}, got ${actual}"
        rm -f "$file"
        return 1
    fi
    echo "   ✅ Checksum verified for $(basename "$file")"
}


echo ""
echo "🌡️  Linking the simulated climates (homeshift_sim)..."
rm -rf ${PWD}/config/custom_components/homeshift_sim
ln -s ${PWD}/.devcontainer/custom_components/homeshift_sim ${PWD}/config/custom_components/homeshift_sim
echo "   ✅ homeshift_sim linked"

echo ""
echo "📦 Installing ha-chauffage..."
CHAUFFAGE_VERSION="v0.11.2"
CHAUFFAGE_URL="https://github.com/armellarcier/ha-chauffage/releases/download/${CHAUFFAGE_VERSION}/ha-chauffage.zip"
# Digest published by GitHub for this release asset.
CHAUFFAGE_SHA256="691cb5ba5a01f8792cb91901296eb79074ed7b960be93708d26b9ad668050df2"

# The installed version is written next to the integration, so that a new
# CHAUFFAGE_VERSION replaces it.
if [ "$(cat ${PWD}/config/custom_components/chauffage/.devcontainer-version 2>/dev/null)" != "${CHAUFFAGE_VERSION}" ]; then
    rm -rf ${PWD}/config/custom_components/chauffage
    echo "   Downloading ha-chauffage ${CHAUFFAGE_VERSION}..."
    if wget -q ${CHAUFFAGE_URL} -O /tmp/ha-chauffage.zip         && verify_sha256 /tmp/ha-chauffage.zip "${CHAUFFAGE_SHA256}"; then
        CHAUFFAGE_TEMP="/tmp/chauffage_temp_$$"
        mkdir -p ${CHAUFFAGE_TEMP}
        unzip -q /tmp/ha-chauffage.zip -d ${CHAUFFAGE_TEMP}
        rm /tmp/ha-chauffage.zip
        # The archive holds the integration's files, at its root or in a folder.
        MANIFEST="$(find ${CHAUFFAGE_TEMP} -name manifest.json -path '*' | head -n 1)"
        if [ -n "${MANIFEST}" ]; then
            mv "$(dirname "${MANIFEST}")" ${PWD}/config/custom_components/chauffage
            echo "${CHAUFFAGE_VERSION}" > ${PWD}/config/custom_components/chauffage/.devcontainer-version
            echo "   ✅ ha-chauffage ${CHAUFFAGE_VERSION} installed"
        else
            echo "   ⚠️  ha-chauffage archive without manifest.json"
        fi
        rm -rf ${CHAUFFAGE_TEMP}
    else
        echo "   ⚠️  Failed to download ha-chauffage"
    fi
else
    echo "   ✅ ha-chauffage ${CHAUFFAGE_VERSION} already installed"
fi

# Its schedules and weeks, on the first start only (ha-chauffage then owns them).
if [ -f ${PWD}/config/custom_components/chauffage/manifest.json ]; then
    PYTHONPATH="${PWD}/config:${PYTHONPATH}" python3 ${PWD}/.devcontainer/seed_chauffage.py ${PWD}/config/.storage/chauffage         || echo "   ⚠️  ha-chauffage not seeded"
fi

echo ""
echo "📦 Installing the requirements Home Assistant needs at its first start..."
# And those of the integrations set up at the first start (calendars, analytics...).
BASE_REQUIREMENTS=$(python3 "${PWD}/.devcontainer/ha_base_requirements.py" analytics hassio infrared radio_frequency local_calendar)
if pip install -q ${BASE_REQUIREMENTS}; then
    echo "   ✅ ${BASE_REQUIREMENTS}"
else
    echo "   ⚠️  Could not install them: the UI may not load"
fi

echo "🚀 Starting Home Assistant in the background..."




# Set the path to custom_components
## This let's us have the structure we want <root>/custom_components/integration_blueprint
## while at the same time have Home Assistant configuration inside <root>/config
## without resulting to symlinks.
export PYTHONPATH="${PWD}:${PWD}/config:${PYTHONPATH}"

# Start Home Assistant
hass --config "${PWD}/config" --debug