# VeriMent Firmware & Hardware Emulation Scaffolding (`emulation/`)

VeriMent keeps domain-specific vehicles (e.g., an underwater ROV's Fossen hydrodynamics or a specific rocket's TVC controller) inside **project repositories** (`<project>/sim/`), while providing **reusable, domain-agnostic emulation scaffolding** here so any flight controller, embedded MCU, or machine firmware plugs in cleanly.

## Supported Emulation Architectures

| Target | Protocol / Bus | Included Scaffolding | Typical Projects |
| :--- | :--- | :--- | :--- |
| **ArduPilot SITL** (`Copter`, `Plane`, `Rover`, `Sub`, `Heli`) | Native UDP JSON physics lockstep (`port 9002`, magic `18458`/`29569`) + MAVLink v2 | [ardupilot_lockstep.py](ardupilot_lockstep.py), [mavlink_bridge.py](mavlink_bridge.py), [dataflash_log.py](dataflash_log.py), [Dockerfile.ardupilot](../solvers/wsl_templates/Dockerfile.ardupilot) | Multirotors, fixed-wing UAVs, UGV rovers, ROVs/USVs |
| **PX4 SITL** | MAVLink v2 TCP lockstep (`port 4560`: `HIL_SENSOR` / `HIL_ACTUATOR_CONTROLS`) | [px4_bridge.py](px4_bridge.py), [mavlink_bridge.py](mavlink_bridge.py) | PX4 drones, VTOLs, autonomous robotics |
| **Virtual MCU / Arduino / 3D Printer** | `VirtualMCUBus` (GPIO, PWM, ADC/thermistor, step/dir, fault latch) | [mcu_harness.py](mcu_harness.py), `GenericMechatronicPlant` | 3D printers (Klipper `linux_mcu`, Marlin), CNC, Arduino (`SimulAVR`/`Wokwi`), STM32/RP2040 (`Renode`/`QEMU`) |

## Plugging In a Custom Project Plant

1. Subclass `PlantModel` in `<project>/sim/my_plant.py` implementing `reset()`, `step(actuators, dt)`, `state_snapshot()`, and optional `inject_fault(name, payload)`.
2. Reference it in `<project>/system.yaml`:
   ```yaml
   software:
     emulation:
       target: mcu_sim        # or: ardupilot | px4 | klipper_sim
       plant_plugin: "sim/my_plant.py"
   ```
3. Or for a full custom compiled-firmware runner (such as a custom ArduSub / ArduCopter multi-phase regression), register a project-local solver via `project.solver_plugins: ["sim/my_sitl.py"]` reusing `emulation.ardupilot_lockstep`, `emulation.mavlink_bridge`, and `emulation.dataflash_log`.

## Building the Generic Multi-Vehicle ArduPilot Container

```bash
# Copter (default), Plane, Rover, or Sub:
docker build -f solvers/wsl_templates/Dockerfile.ardupilot \
  --build-arg VEHICLE=Copter -t ag-env-ardupilot:copter .
```
