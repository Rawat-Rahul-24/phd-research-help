#!/usr/bin/env bash
# One-stop launcher for phd-search-help.
# Checks requirements, installs Python if missing, sets up the venv, installs
# dependencies, initializes the database, loads seed data, fetches studentships
# if none exist, refreshes stale data, and starts the local web UI.
# Works from any terminal: just run ./run.sh

set -euo pipefail

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
PYTHON="${VENV_DIR}/bin/python"
PIP="${VENV_DIR}/bin/pip"
DB_DIR="${SCRIPT_DIR}/data"
LOG_FILE="${SCRIPT_DIR}/run.log"

MIN_PYTHON_MAJOR=3
MIN_PYTHON_MINOR=11

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
log() {
    local msg="$1"
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$msg" | tee -a "$LOG_FILE"
}

error() {
    local msg="$1"
    printf '[ERROR %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$msg" | tee -a "$LOG_FILE" >&2
}

ok() {
    printf '  ✓ %s\n' "$1"
}

warn() {
    printf '  ⚠ %s\n' "$1" >&2
}

print_header() {
    cat <<'EOF'

========================================
  phd-search-help launcher
  Funded UK PhD studentships search
========================================

EOF
}

# ---------------------------------------------------------------------------
# OS detection
# ---------------------------------------------------------------------------
detect_os() {
    if [[ "$OSTYPE" == "linux-gnu"* ]]; then
        if command -v apt >/dev/null 2>&1; then
            echo "debian"
        elif command -v dnf >/dev/null 2>&1; then
            echo "fedora"
        elif command -v yum >/dev/null 2>&1; then
            echo "fedora"
        elif command -v pacman >/dev/null 2>&1; then
            echo "arch"
        elif command -v zypper >/dev/null 2>&1; then
            echo "suse"
        else
            echo "linux-unknown"
        fi
    elif [[ "$OSTYPE" == "darwin"* ]]; then
        echo "macos"
    else
        echo "unknown"
    fi
}

# ---------------------------------------------------------------------------
# Python installation
# ---------------------------------------------------------------------------
get_python_version() {
    python3 --version 2>&1 | awk '{print $2}'
}

python_is_ok() {
    if ! command -v python3 >/dev/null 2>&1; then
        return 1
    fi
    local version major minor
    version=$(get_python_version)
    major=$(echo "$version" | cut -d. -f1)
    minor=$(echo "$version" | cut -d. -f2)
    [[ "$major" -gt $MIN_PYTHON_MAJOR ]] || { [[ "$major" -eq $MIN_PYTHON_MAJOR ]] && [[ "$minor" -ge $MIN_PYTHON_MINOR ]]; }
}

install_python() {
    local os
    os=$(detect_os)
    log "Python ${MIN_PYTHON_MAJOR}.${MIN_PYTHON_MINOR}+ is required but not found."
    log "Detected OS package family: ${os}"

    case "$os" in
        debian)
            log "Installing Python via apt..."
            if command -v sudo >/dev/null 2>&1; then
                sudo apt-get update >> "$LOG_FILE" 2>&1
                sudo apt-get install -y python3 python3-venv python3-pip python3-dev >> "$LOG_FILE" 2>&1
            else
                apt-get update >> "$LOG_FILE" 2>&1
                apt-get install -y python3 python3-venv python3-pip python3-dev >> "$LOG_FILE" 2>&1
            fi
            ;;
        fedora)
            log "Installing Python via dnf..."
            if command -v sudo >/dev/null 2>&1; then
                sudo dnf install -y python3 python3-pip python3-devel >> "$LOG_FILE" 2>&1
            else
                dnf install -y python3 python3-pip python3-devel >> "$LOG_FILE" 2>&1
            fi
            ;;
        arch)
            log "Installing Python via pacman..."
            if command -v sudo >/dev/null 2>&1; then
                sudo pacman -Sy --noconfirm python python-pip >> "$LOG_FILE" 2>&1
            else
                pacman -Sy --noconfirm python python-pip >> "$LOG_FILE" 2>&1
            fi
            ;;
        suse)
            log "Installing Python via zypper..."
            if command -v sudo >/dev/null 2>&1; then
                sudo zypper install -y python3 python3-pip python3-devel >> "$LOG_FILE" 2>&1
            else
                zypper install -y python3 python3-pip python3-devel >> "$LOG_FILE" 2>&1
            fi
            ;;
        macos)
            log "macOS detected. Trying to install Python via Homebrew..."
            if ! command -v brew >/dev/null 2>&1; then
                log "Homebrew not found. Installing Homebrew..."
                /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" >> "$LOG_FILE" 2>&1 || {
                    error "Failed to install Homebrew. Please install Python ${MIN_PYTHON_MAJOR}.${MIN_PYTHON_MINOR}+ manually from https://www.python.org/downloads/"
                    exit 1
                }
            fi
            brew install python@3.12 >> "$LOG_FILE" 2>&1 || {
                error "Failed to install Python via Homebrew."
                exit 1
            }
            brew link python@3.12 --force >> "$LOG_FILE" 2>&1 || true
            ;;
        *)
            error "Cannot automatically install Python on this system."
            error "Please install Python ${MIN_PYTHON_MAJOR}.${MIN_PYTHON_MINOR} or newer and make sure 'python3' is on your PATH."
            error "Download: https://www.python.org/downloads/"
            exit 1
            ;;
    esac

    if ! python_is_ok; then
        error "Python installation succeeded but 'python3' still does not meet the required version."
        error "Try opening a new terminal and running the script again."
        exit 1
    fi
    ok "Python $(get_python_version) installed and available"
}

# ---------------------------------------------------------------------------
# Requirement checks
# ---------------------------------------------------------------------------
check_python() {
    log "Checking Python installation..."
    if python_is_ok; then
        ok "Python $(get_python_version) found"
        return 0
    fi

    if command -v python3 >/dev/null 2>&1; then
        warn "Python $(get_python_version) is too old. Will try to install a newer version."
    else
        warn "Python 3 is not installed. Will try to install it automatically."
    fi

    install_python
}

check_pip() {
    if ! python3 -m pip --version >/dev/null 2>&1; then
        log "pip not found; installing pip..."
        python3 -m ensurepip --upgrade >> "$LOG_FILE" 2>&1 || {
            error "Could not install pip. Please install pip for python3."
            exit 1
        }
        ok "pip installed"
    else
        ok "pip is available"
    fi
}

# ---------------------------------------------------------------------------
# Environment setup
# ---------------------------------------------------------------------------
ensure_venv() {
    log "Setting up virtual environment..."
    if [[ -d "$VENV_DIR" ]] && [[ -x "$PYTHON" ]]; then
        ok "Virtual environment already exists at ${VENV_DIR}"
        # If the existing venv has no pip, reinstall/upgrade pip so installs work.
        if [[ ! -x "$PIP" ]] && [[ ! -x "${VENV_DIR}/bin/pip3" ]]; then
            log "Existing venv is missing pip; installing pip..."
            "$PYTHON" -m ensurepip --upgrade >> "$LOG_FILE" 2>&1 || {
                error "Could not install pip into the existing virtual environment."
                exit 1
            }
            ok "pip installed in virtual environment"
        fi
    else
        log "Creating virtual environment..."
        python3 -m venv "$VENV_DIR" --upgrade-deps || {
            error "Failed to create virtual environment."
            exit 1
        }
        ok "Virtual environment created"
    fi

    # Prefer venv pip, but allow pip3 alias
    if [[ -x "$PIP" ]]; then
        :  # already set
    elif [[ -x "${VENV_DIR}/bin/pip3" ]]; then
        PIP="${VENV_DIR}/bin/pip3"
    fi

    if [[ ! -x "$PYTHON" ]]; then
        error "Expected Python interpreter not found: ${PYTHON}"
        exit 1
    fi
    if [[ ! -x "$PIP" ]]; then
        error "Expected pip not found in virtual environment: ${PIP}"
        exit 1
    fi
}

install_dependencies() {
    log "Installing/updating project dependencies..."
    "$PIP" install --upgrade pip >> "$LOG_FILE" 2>&1 || {
        error "Failed to upgrade pip. See ${LOG_FILE} for details."
        exit 1
    }
    if "$PIP" install -e "${SCRIPT_DIR}[dev,llm]" >> "$LOG_FILE" 2>&1; then
        ok "Dependencies installed"
    else
        error "Failed to install dependencies. See ${LOG_FILE} for details."
        exit 1
    fi
}

# ---------------------------------------------------------------------------
# Database and seed data
# ---------------------------------------------------------------------------
init_database() {
    log "Initializing database..."
    if [[ ! -d "$DB_DIR" ]]; then
        mkdir -p "$DB_DIR"
    fi
    if "$PYTHON" -m phd_search init-db >> "$LOG_FILE" 2>&1; then
        ok "Database initialized"
    else
        error "Failed to initialize database. See ${LOG_FILE} for details."
        exit 1
    fi
}

load_seed_data() {
    log "Loading university seed data..."
    if "$PYTHON" -m phd_search load-seed >> "$LOG_FILE" 2>&1; then
        ok "University seed data loaded"
    else
        error "Failed to load seed data. See ${LOG_FILE} for details."
        exit 1
    fi
}

# ---------------------------------------------------------------------------
# Data fetch decisions
# ---------------------------------------------------------------------------
db_exists() {
    local db_path
    db_path=$(cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.config import db_path
print(db_path())
PY
)
    [[ -f "$db_path" ]]
}

seed_loaded() {
    local count
    count=$(cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.core import store
conn = store.connect()
try:
    print(conn.execute("SELECT COUNT(*) FROM universities").fetchone()[0])
finally:
    conn.close()
PY
)
    [[ "$count" -gt 0 ]]
}

studentships_exist() {
    local count
    count=$(cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.core import store
conn = store.connect()
try:
    print(conn.execute("SELECT COUNT(*) FROM studentships").fetchone()[0])
finally:
    conn.close()
PY
)
    [[ "$count" -gt 0 ]]
}

auto_refresh_enabled() {
    local enabled
    enabled=$(cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.config import auto_refresh_on_stale
print("true" if auto_refresh_on_stale() else "false")
PY
)
    [[ "$enabled" == "true" ]]
}

stale_threshold_days() {
    cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.config import stale_days_threshold
print(stale_days_threshold())
PY
}

data_is_fresh() {
    local threshold
    threshold=$(stale_threshold_days)
    local latest_seen
    latest_seen=$(cd "$SCRIPT_DIR" && "$PYTHON" - <<'PY'
from phd_search.core import store
conn = store.connect()
try:
    row = conn.execute("SELECT MAX(last_seen) FROM studentships WHERE status='open'").fetchone()
    print(row[0] if row and row[0] else "")
finally:
    conn.close()
PY
)
    if [[ -z "$latest_seen" ]]; then
        return 1
    fi
    local latest_epoch today_epoch
    latest_epoch=$(date -d "$latest_seen" +%s 2>/dev/null || echo 0)
    today_epoch=$(date +%s)
    local days_diff=$(( (today_epoch - latest_epoch) / 86400 ))
    [[ $days_diff -le $threshold ]]
}

fetch_data() {
    log "Fetching studentship data from all enabled sources..."
    if "$PYTHON" -m phd_search scrape >> "$LOG_FILE" 2>&1; then
        ok "Source scraping completed"
    else
        error "Some scrapers failed. Continuing anyway; see ${LOG_FILE} for details."
    fi

    log "Harvesting supervisor information..."
    if "$PYTHON" -m phd_search harvest-supervisors >> "$LOG_FILE" 2>&1; then
        ok "Supervisor harvesting completed"
    else
        error "Supervisor harvesting failed. Continuing anyway; see ${LOG_FILE}."
    fi

    log "Enriching supervisor profiles..."
    if "$PYTHON" -m phd_search enrich-supervisors >> "$LOG_FILE" 2>&1; then
        ok "Supervisor enrichment completed"
    else
        error "Supervisor enrichment failed. Continuing anyway; see ${LOG_FILE}."
    fi

    log "Expiring old listings..."
    if "$PYTHON" -m phd_search expire >> "$LOG_FILE" 2>&1; then
        ok "Expiry sweep completed"
    else
        error "Expiry sweep failed. See ${LOG_FILE}."
    fi
}

refresh_data() {
    log "Running a full refresh (this may take a few minutes)..."
    if "$PYTHON" -m phd_search refresh >> "$LOG_FILE" 2>&1; then
        ok "Refresh completed"
    else
        error "Refresh had errors but will continue. See ${LOG_FILE}."
    fi
}

# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------
main() {
    print_header | tee -a "$LOG_FILE"

    check_python
    check_pip
    ensure_venv
    install_dependencies

    if db_exists && seed_loaded; then
        ok "Database and seed data already present"
    elif db_exists; then
        log "Database exists but seed data is missing."
        load_seed_data
    else
        init_database
        load_seed_data
    fi

    if studentships_exist; then
        ok "Studentship data already present"
        if auto_refresh_enabled; then
            if data_is_fresh; then
                ok "Data is fresh; skipping refresh"
            else
                local threshold
                threshold=$(stale_threshold_days)
                log "Data is older than ${threshold} days; refreshing..."
                refresh_data
            fi
        else
            ok "Auto-refresh on stale data is disabled; skipping refresh"
        fi
    else
        log "No studentship data found. Running first-time data fetch..."
        fetch_data
    fi

    log "Starting the web UI..."
    ok "Open http://127.0.0.1:8000 in your browser once the server starts"
    ok "Press Ctrl+C in this terminal to stop the server"
    echo ""

    # tail -f would keep the script alive; but we just exec uvicorn via the CLI.
    exec "$PYTHON" -m phd_search serve "$@"
}

main "$@"
