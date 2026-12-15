#!/bin/bash
set -euo pipefail

source /app/scripts/color_output.sh

declare -g SERVER_PID=""
declare -g SHUTDOWN_INITIATED=false
declare -g SHUTDOWN_SIGNAL_SENT=false

validate_environment() {
    print_info "Validating environment variables..."
    
    local required_vars=(
        "SERVER_NAME"
        "ADMIN_PASSWORD"
        "MAX_PLAYERS"
        "SERVER_PORT"
        "REST_API_PORT"
    )
    
    for var in "${required_vars[@]}"; do
        if [[ -z "${!var:-}" ]]; then
            print_error "Required environment variable $var is not set"
            exit 1
        fi
    done
    
    if [[ $SERVER_PORT -lt 1024 || $SERVER_PORT -gt 65535 ]]; then
        print_error "SERVER_PORT must be between 1024 and 65535"
        exit 1
    fi
    
    if [[ $REST_API_PORT -lt 1024 || $REST_API_PORT -gt 65535 ]]; then
        print_error "REST_API_PORT must be between 1024 and 65535"
        exit 1
    fi
    
    if [[ $MAX_PLAYERS -lt 1 || $MAX_PLAYERS -gt 32 ]]; then
        print_error "MAX_PLAYERS must be between 1 and 32"
        exit 1
    fi
    
    print_success "Environment validation completed"
}

setup_permissions() {
    print_info "Setting up directory permissions..."
    
    # Handle PUID and PGID
    if [[ $EUID -eq 0 ]]; then
        local puid=${PUID:-1002}
        local pgid=${PGID:-1002}
        
        # Guard against privileged UID/GID (0 = root)
        if [[ "$puid" -eq 0 ]] || [[ "$pgid" -eq 0 ]]; then
            print_warn "PUID=$puid or PGID=$pgid is root. Skipping user modification."
            print_warn "Container will run as default steam user (UID: $(id -u steam), GID: $(id -g steam))."
        else
            print_info "Ensuring steam user matches PUID:PGID ($puid:$pgid)..."
            
            # Modify group first
            if [[ "$(id -g steam)" != "$pgid" ]]; then
                groupmod -o -g "$pgid" steam
            fi
            
            # Modify user
            if [[ "$(id -u steam)" != "$puid" ]]; then
                usermod -o -u "$puid" steam
            fi
        fi
    fi

    local directories=(
        "/home/steam/palworld_server"
        "/home/steam/backups"
        "/home/steam/logs"
        "/home/steam/logs/palworld"
        "/home/steam/palworld_server/Pal/Saved"
        "/home/steam/palworld_server/Pal/Saved/Config"
        "/home/steam/palworld_server/Pal/Saved/Config/LinuxServer"
    )
    
    for dir in "${directories[@]}"; do
        if [[ ! -d "$dir" ]]; then
            mkdir -p "$dir"
        fi
        
        if [[ $EUID -eq 0 ]]; then
            chown -R steam:steam "$dir"
        fi
    done
    
    # Ensure home directory permissions
    if [[ $EUID -eq 0 ]]; then
        chown steam:steam /home/steam
    fi

    print_success "Directory permissions configured"
}

optimize_fex_environment() {
    print_info "Optimizing FEX environment for ARM64..."
    
    export FEX_ENABLE_JIT_CACHE=1
    export FEX_JIT_CACHE_SIZE=1024
    export FEX_ENABLE_VIXL_SIMULATOR=0
    export FEX_ENABLE_VIXL_DISASSEMBLER=0
    export FEX_ENABLE_LAZY_MEMORY_DELETION=1
    export FEX_ENABLE_STATIC_REGISTER_ALLOCATION=1
    
    print_success "FEX optimization applied"
}

initialize_backup_system() {
    if [[ "${BACKUP_ENABLED:-true}" == "true" ]]; then
        print_info "Initializing backup system..."
        mkdir -p /home/steam/backups/automatic /home/steam/backups/manual
        print_success "Backup system initialized"
    else
        print_warn "Backup system disabled"
    fi
}

setup_monitoring() {
    print_info "Configuring monitoring system..."
    
    local monitoring_mode=${MONITORING_MODE:-both}
    case $monitoring_mode in
        "logs"|"prometheus"|"both")
            print_success "Monitoring mode set to: $monitoring_mode"
            ;;
        *)
            print_warn "Invalid monitoring mode '$monitoring_mode', defaulting to 'both'"
            export MONITORING_MODE="both"
            ;;
    esac
}

setup_signal_handlers() {
    forward_shutdown_to_manager() {
        if [[ "$SHUTDOWN_SIGNAL_SENT" == "true" ]]; then
            return 0
        fi
        if [[ -n "${SERVER_PID:-}" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
            print_info "Forwarding SIGTERM to server manager (PID: $SERVER_PID)..."
            kill -TERM "$SERVER_PID" 2>/dev/null || true
            SHUTDOWN_SIGNAL_SENT=true
            return 0
        fi
        return 1
    }

    graceful_shutdown() {
        if [[ "$SHUTDOWN_INITIATED" == "true" ]]; then
            return 0
        fi

        SHUTDOWN_INITIATED=true
        print_warn "Graceful shutdown initiated..."

        if forward_shutdown_to_manager; then
            print_info "Waiting for server manager to finish graceful shutdown..."
        else
            print_info "Server manager not ready yet; shutdown will be forwarded once started"
        fi
    }

    trap graceful_shutdown SIGTERM SIGINT SIGQUIT
}

wait_for_server() {
    # A trapped signal interrupts `wait` with 128+signal even though the
    # child is still alive, so keep waiting until the manager actually exits.
    local exit_code=0
    while true; do
        if wait "$SERVER_PID"; then
            exit_code=$?
            break
        else
            exit_code=$?
            if kill -0 "$SERVER_PID" 2>/dev/null; then
                continue
            fi
            break
        fi
    done
    return "$exit_code"
}

run_server() {
    cd /app
    print_info "Starting server with mode: ${1:---start-server}"
    
    # Prefix commands with gosu if running as root
    local cmd_prefix=""
    if [[ $EUID -eq 0 ]]; then
        cmd_prefix="gosu steam"
    fi

    case "${1:---start-server}" in
        "--start-server")
            print_info "Launching Palworld server manager..."
            $cmd_prefix python -m src.server_manager &
            SERVER_PID=$!
            print_success "Server started with PID: $SERVER_PID"
            if [[ "$SHUTDOWN_INITIATED" == "true" ]]; then
                forward_shutdown_to_manager || true
            fi
            if wait_for_server; then
                local exit_code=$?
            else
                local exit_code=$?
            fi
            print_info "Server exited with code: $exit_code"
            exit $exit_code
            ;;
        "--backup-only")
            print_info "Starting backup-only mode..."
            $cmd_prefix palworld-backup &
            SERVER_PID=$!
            if [[ "$SHUTDOWN_INITIATED" == "true" ]]; then
                forward_shutdown_to_manager || true
            fi
            if wait_for_server; then
                exit 0
            else
                exit $?
            fi
            ;;
        "--health-check")
            print_info "Running health check..."
            exec $cmd_prefix python /usr/local/bin/healthcheck
            ;;
        "--shell")
            print_info "Starting interactive shell..."
            if [[ -n "$cmd_prefix" ]]; then
                exec $cmd_prefix /bin/bash
            else
                exec /bin/bash
            fi
            ;;
        "--supervisor")
            print_info "Starting supervisor mode..."
            exec $cmd_prefix supervisord -c /etc/supervisor/conf.d/palworld.conf
            ;;
        *)
            print_info "Starting server with custom arguments: $*"
            $cmd_prefix python -m src.server_manager "$@" &
            SERVER_PID=$!
            if [[ "$SHUTDOWN_INITIATED" == "true" ]]; then
                forward_shutdown_to_manager || true
            fi
            if wait_for_server; then
                exit 0
            else
                exit $?
            fi
            ;;
    esac
}

main() {
    print_info "=== Palworld Server Entrypoint ==="
    print_info "Architecture: $(uname -m)"
    print_info "Server Name: ${SERVER_NAME}"
    print_info "Max Players: ${MAX_PLAYERS}"
    print_info "Ports: Game=${SERVER_PORT}, API=${REST_API_PORT}"
    
    validate_environment
    setup_permissions
    optimize_fex_environment
    initialize_backup_system
    setup_monitoring
    setup_signal_handlers
    
    print_success "Initialization completed successfully"
    run_server "$@"
}

main "$@"
