# Sim-to-Real Calibration Store

Every time a physical build or coupon test is measured on the bench, record its
`predicted vs. measured` residual in `records/<project>_<test>.yaml`.

## Record Schema

```yaml
record_id: squid_v8_pool_trim_01
project_id: squid_v8
date: 2026-12-20
check_id: rov.hydrostatics_trim
solver: rov_hydrodynamics
measurements:
  - metric: trimmed_dry_kg
    predicted: 17.20
    measured: 17.45
    unit: kg
  - metric: bollard_thrust_per_motor_N
    predicted: 65.0
    measured: 58.2
    unit: N
notes: "Measured in freshwater tank with digital luggage scale + calibrated kitchen scale."
updated_library_files:
  - library/components/components.yaml
```

Over time, `Environment` uses these records to display verified solver error bars
directly inside every Go/No-Go Readiness Dossier.
