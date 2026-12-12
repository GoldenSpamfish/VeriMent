"""Domain-Agnostic Firmware SITL & Hardware Emulation Scaffolding (`emulation`).

Provides reusable lockstep bridges, telemetry codecs, log verifiers, and virtual-MCU buses
for ArduPilot, PX4, Arduino/AVR, STM32/Renode/QEMU, and 3D-printer Klipper/Marlin targets.
"""

from emulation.ardupilot_lockstep import (
    ESCNeutralArmingGate,
    encode_ardupilot_state_packet,
    run_local_ardupilot_udp_lockstep,
    unpack_ardupilot_servo_packet,
    write_generic_sitl_plot,
)
from emulation.base import (
    EmulationResult,
    Generic6DOFPlant,
    GenericMechatronicPlant,
    MissionPhase,
    PlantModel,
    load_plant_plugin,
)
from emulation.dataflash_log import ArduPilotLogWriter, verify_bin_log
from emulation.mavlink_bridge import MavlinkFrame, MavlinkStreamParser, pack_mavlink2, x25_crc
from emulation.mcu_harness import (
    ReferencePrinterMCUController,
    VirtualMCUBus,
    default_mechatronic_phases,
    run_mcu_emulation_suite,
)
from emulation.px4_bridge import (
    PX4Config,
    PX4LockstepBridge,
    pack_hil_sensor,
    unpack_hil_actuator_controls,
)

__all__ = [
    "PlantModel",
    "MissionPhase",
    "EmulationResult",
    "Generic6DOFPlant",
    "GenericMechatronicPlant",
    "load_plant_plugin",
    "ESCNeutralArmingGate",
    "unpack_ardupilot_servo_packet",
    "encode_ardupilot_state_packet",
    "run_local_ardupilot_udp_lockstep",
    "write_generic_sitl_plot",
    "ArduPilotLogWriter",
    "verify_bin_log",
    "pack_mavlink2",
    "x25_crc",
    "MavlinkFrame",
    "MavlinkStreamParser",
    "VirtualMCUBus",
    "ReferencePrinterMCUController",
    "default_mechatronic_phases",
    "run_mcu_emulation_suite",
    "PX4Config",
    "PX4LockstepBridge",
    "pack_hil_sensor",
    "unpack_hil_actuator_controls",
]
