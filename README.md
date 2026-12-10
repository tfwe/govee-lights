# govee-lights

Standalone NixOS app flake for local Govee H6008 lighting control (UDP LAN API first with BLE GATT fallback), HTTP API & web control panel, dynamic HTTP Shortcuts export, and zero-dependency NOAA astral + fixed-time scheduling.

Conforms to `tfwe/pi-nixos` `docs/app-flake-contract.md` and `docs/govee-lights-flake-spec.md` (ADR D-54).

## Flake Outputs

- `packages.{aarch64-linux,x86_64-linux}.default`
- `checks.{aarch64-linux,x86_64-linux}.default`
- `devShells.{aarch64-linux,x86_64-linux}.default`
- `nixosModules.default`

## Consumer Wiring (`tfwe/pi-nixos`)

```nix
inputs.govee-lights = {
  url = "github:tfwe/govee-lights";
  inputs.nixpkgs.follows = "nixpkgs";
};
```

All Tier 1 identifiers (bulb LAN IPs, BLE MAC addresses, Tailscale bind IP, coordinates) are supplied at runtime via `sops-nix` rendered files (`devicesFile` and `environmentFile`) and never committed to Git.

## Local Development

```bash
nix develop --command pytest -q
nix flake check
```
