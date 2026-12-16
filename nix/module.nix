{ self }:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.govee-lights;
  defaultPkg = self.packages.${pkgs.stdenv.hostPlatform.system}.default;

  timerSandboxBase = {
    User = cfg.user;
    Group = cfg.group;
    ProtectSystem = "strict";
    ProtectHome = true;
    PrivateTmp = true;
    PrivateDevices = true;
    NoNewPrivileges = true;
    UMask = "0027";
    CapabilityBoundingSet = "";
    AmbientCapabilities = "";
    RestrictNamespaces = true;
    RestrictRealtime = true;
    ProtectKernelLogs = true;
    ProtectClock = true;
    ProtectHostname = true;
    ProtectKernelTunables = true;
    ProtectKernelModules = true;
    ProtectControlGroups = true;
    LockPersonality = true;
    RestrictSUIDSGID = true;
    SystemCallArchitectures = "native";
    RestrictAddressFamilies = [ "AF_UNIX" "AF_INET" ];
  };
in
{
  options.services.govee-lights = {
    enable = lib.mkEnableOption "Govee H6008 LAN/BLE lighting service";

    package = lib.mkOption {
      type = lib.types.package;
      default = defaultPkg;
      description = "The govee-lights package to run.";
    };

    user = lib.mkOption {
      type = lib.types.str;
      default = "govee";
      description = "Dedicated unprivileged system user (never root).";
    };

    group = lib.mkOption {
      type = lib.types.str;
      default = "govee";
      description = "Primary system group for the govee-lights service.";
    };

    port = lib.mkOption {
      type = lib.types.port;
      default = 8900;
      description = "HTTP API and control panel TCP port.";
    };

    environmentFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = ''
        Path to a sops-nix rendered EnvironmentFile providing GOVEE_BIND_HOST
        (e.g. from sops.placeholder.pi_tailscale_ip), optional GOVEE_PUBLIC_URL,
        and optional GOVEE_LATITUDE / GOVEE_LONGITUDE for astral schedules.
      '';
    };

    devicesFile = lib.mkOption {
      type = lib.types.path;
      description = ''
        Path to a sops-nix rendered JSON file mapping device names (e.g. left, right)
        to {"ip": "...", "ble": "..."}.
      '';
    };

    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/govee-lights";
      description = "Mutable state directory for astral schedule markers.";
    };

    unblockBluetooth = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Run rfkill unblock bluetooth in ExecStartPre as root (+) before starting.";
    };

    onFailure = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "watchdog-alert@%n.service" ];
      description = "Systemd units to trigger on service failure.";
    };

    schedules = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable declarative astral (sunrise/sunset) and 04:00 off timers.";
      };

      offTime = lib.mkOption {
        type = lib.types.str;
        default = "04:00";
        description = "Local HH:MM time (in GOVEE_TIMEZONE) to turn lights off.";
      };

      sunriseOffsetMinutes = lib.mkOption {
        type = lib.types.int;
        default = 180;
        description = "Minutes after sunrise to apply natural white (4000K, 85%).";
      };

      sunriseKelvin = lib.mkOption {
        type = lib.types.int;
        default = 4000;
        description = "Color temperature in Kelvin for the sunrise schedule.";
      };

      sunriseBrightness = lib.mkOption {
        type = lib.types.int;
        default = 85;
        description = "Brightness percentage (1-100) for the sunrise schedule.";
      };

      sunsetOffsetMinutes = lib.mkOption {
        type = lib.types.int;
        default = 165;
        description = "Minutes after sunset to apply evening magenta (255,0,255 at 100%).";
      };

      sunsetRgb = lib.mkOption {
        type = lib.types.str;
        default = "255,0,255";
        description = "Comma-separated R,G,B for the sunset schedule.";
      };

      sunsetBrightness = lib.mkOption {
        type = lib.types.int;
        default = 100;
        description = "Brightness percentage (1-100) for the sunset schedule.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.user != "root";
        message = "services.govee-lights.user must be a dedicated unprivileged system user, never 'root'.";
      }
      {
        assertion = cfg.environmentFile != null;
        message = "services.govee-lights.environmentFile must be set (providing GOVEE_BIND_HOST via sops-nix).";
      }
    ];

    users.users.${cfg.user} = {
      isSystemUser = true;
      group = cfg.group;
      extraGroups = [ "bluetooth" ];
      home = cfg.stateDir;
      createHome = false;
    };

    users.groups.${cfg.group} = { };
    users.groups.bluetooth = { };

    systemd.tmpfiles.rules = [
      "d ${cfg.stateDir} 0750 ${cfg.user} ${cfg.group} -"
    ];

    systemd.services.govee-lights = {
      description = "Govee H6008 LAN/BLE lighting service (HTTP API + control panel)";
      after = [ "network-online.target" "bluetooth.target" "bluetooth.service" "tailscaled.service" ];
      wants = [ "network-online.target" "bluetooth.target" "bluetooth.service" ];
      wantedBy = [ "multi-user.target" ];
      onFailure = cfg.onFailure;

      environment = {
        GOVEE_PORT = toString cfg.port;
        GOVEE_DEVICES_FILE = toString cfg.devicesFile;
        GOVEE_STATE_DIR = cfg.stateDir;
      };

      serviceConfig = {
        Type = "simple";
        User = cfg.user;
        Group = cfg.group;
        SupplementaryGroups = [ "bluetooth" ];
        EnvironmentFile = [ cfg.environmentFile ];
        ExecStart = "${cfg.package}/bin/govee-lights";
        Restart = "on-failure";
        RestartSec = 5;

        # Hardening parity baseline (ADR D-42 / D-45 / D-49 / D-54)
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        # Documented BLE/USB hardware exemption (docs/govee-lights-flake-spec.md section 7)
        PrivateDevices = false;
        PrivateNetwork = false;
        NoNewPrivileges = true;
        UMask = "0027";
        CapabilityBoundingSet = "";
        AmbientCapabilities = "";
        RestrictNamespaces = true;
        RestrictRealtime = true;
        ProtectKernelLogs = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectControlGroups = true;
        LockPersonality = true;
        RestrictSUIDSGID = true;
        SystemCallArchitectures = "native";
        RestrictAddressFamilies = [ "AF_BLUETOOTH" "AF_UNIX" "AF_INET" ];
        ReadWritePaths = [ cfg.stateDir ];
      } // lib.optionalAttrs cfg.unblockBluetooth {
        ExecStartPre = "+${pkgs.util-linux}/bin/rfkill unblock bluetooth";
      };
    };

    systemd.services.govee-lights-off = lib.mkIf cfg.schedules.enable {
      description = "Turn Govee lights off on schedule";
      after = [ "govee-lights.service" ];
      onFailure = cfg.onFailure;
      environment = {
        GOVEE_PORT = toString cfg.port;
        GOVEE_STATE_DIR = cfg.stateDir;
      };
      serviceConfig = timerSandboxBase // {
        Type = "oneshot";
        EnvironmentFile = [ cfg.environmentFile ];
        ReadWritePaths = [ cfg.stateDir ];
        ExecStart = "${cfg.package}/bin/govee-lights-ctl off-at ${cfg.schedules.offTime}";
      };
    };

    systemd.timers.govee-lights-off = lib.mkIf cfg.schedules.enable {
      description = "Daily 04:00 off timer for Govee lights";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* *:00:00";
        AccuracySec = "15s";
        Persistent = false;
        Unit = "govee-lights-off.service";
      };
    };

    systemd.services.govee-lights-astral = lib.mkIf cfg.schedules.enable {
      description = "Apply sunrise/sunset astral lighting schedules";
      after = [ "govee-lights.service" ];
      onFailure = cfg.onFailure;
      environment = {
        GOVEE_PORT = toString cfg.port;
        GOVEE_STATE_DIR = cfg.stateDir;
        GOVEE_SUNRISE_OFFSET_MIN = toString cfg.schedules.sunriseOffsetMinutes;
        GOVEE_SUNRISE_KELVIN = toString cfg.schedules.sunriseKelvin;
        GOVEE_SUNRISE_BRIGHTNESS = toString cfg.schedules.sunriseBrightness;
        GOVEE_SUNSET_OFFSET_MIN = toString cfg.schedules.sunsetOffsetMinutes;
        GOVEE_SUNSET_RGB = cfg.schedules.sunsetRgb;
        GOVEE_SUNSET_BRIGHTNESS = toString cfg.schedules.sunsetBrightness;
      };
      serviceConfig = timerSandboxBase // {
        Type = "oneshot";
        EnvironmentFile = [ cfg.environmentFile ];
        ReadWritePaths = [ cfg.stateDir ];
        ExecStart = "${cfg.package}/bin/govee-lights-ctl astral-tick";
      };
    };

    systemd.timers.govee-lights-astral = lib.mkIf cfg.schedules.enable {
      description = "Periodic astral sunrise/sunset scheduler for Govee lights";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* *:*:00";
        AccuracySec = "15s";
        Persistent = false;
        Unit = "govee-lights-astral.service";
      };
    };
  };
}
