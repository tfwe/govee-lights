{
  description = "Standalone Govee H6008 LAN/BLE lighting service and NixOS module";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      systems = [ "aarch64-linux" "x86_64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      mkPackage = pkgs:
        pkgs.python3Packages.buildPythonApplication {
          pname = "govee-lights";
          version = "0.1.0";
          pyproject = true;
          src = ./.;

          build-system = with pkgs.python3Packages; [
            setuptools
          ];

          dependencies = with pkgs.python3Packages; [
            bleak
            dbus-fast
          ];

          nativeCheckInputs = with pkgs.python3Packages; [
            pytestCheckHook
          ];

          pythonImportsCheck = [
            "govee_lights"
            "govee_lights.govee"
            "govee_lights.lan"
            "govee_lights.service"
            "govee_lights.solar"
            "govee_lights.shortcuts"
            "govee_lights.ctl"
          ];
        };
    in
    {
      packages = forAllSystems (pkgs: {
        default = mkPackage pkgs;
        govee-lights = mkPackage pkgs;
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [
              ps.bleak
              ps.dbus-fast
              ps.pytest
              ps.mypy
            ]))
            pkgs.ruff
          ];
        };
      });

      checks = forAllSystems (pkgs:
        let
          pkg = mkPackage pkgs;
        in
        {
          default = pkgs.runCommand "govee-lights-check" {
            nativeBuildInputs = [
              pkgs.ruff
              (pkgs.python3.withPackages (ps: [
                ps.bleak
                ps.dbus-fast
                ps.pytest
              ]))
            ];
          } ''
            cp -r ${./.} ./src
            chmod -R u+w ./src
            cd ./src
            ruff check src tests clients
            PYTHONPATH=src pytest -q tests
            test -x ${pkg}/bin/govee-lights
            test -x ${pkg}/bin/govee-lights-ctl
            test -x ${pkg}/bin/govee-lights-shortcuts
            touch $out
          '';
        }
      );

      nixosModules.default = import ./nix/module.nix { inherit self; };
    };
}
