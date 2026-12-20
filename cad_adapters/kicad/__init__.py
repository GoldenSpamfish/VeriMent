"""Domain-agnostic KiCad 10 programmatic EDA modeler (`cad_adapters.kicad`)."""

from cad_adapters.kicad.libraries import (
    FootprintDef,
    FootprintLibraryCache,
    PadDef,
    SymbolDef,
    SymbolLibraryCache,
    SymbolPin,
    find_footprint_dir,
    find_kicad_bin,
    find_kicad_cli,
    find_kicad_python,
    find_kicad_share,
    find_ngspice_dll,
    find_symbol_dir,
)
from cad_adapters.kicad.pcb_builder import (
    PCBBuilder,
    PlacementSpec,
    RouteRule,
    ZoneSpec,
    parse_kicad_netlist,
)
from cad_adapters.kicad.router import MultiLayerRouter, PadObstacle, SilkTextItem, TrackSeg, ViaItem
from cad_adapters.kicad.schematic import (
    CustomDRCRule,
    NetClassSpec,
    PlacedComponent,
    SchematicBuilder,
    sym_pin_world,
)
from cad_adapters.kicad.stackup import STACKUP_PRESETS, StackupLayer, StackupSpec, resolve_stackup

__all__ = [
    "CustomDRCRule",
    "FootprintDef",
    "FootprintLibraryCache",
    "MultiLayerRouter",
    "NetClassSpec",
    "PCBBuilder",
    "PadDef",
    "PadObstacle",
    "PlacedComponent",
    "PlacementSpec",
    "RouteRule",
    "STACKUP_PRESETS",
    "SchematicBuilder",
    "SilkTextItem",
    "StackupLayer",
    "StackupSpec",
    "SymbolDef",
    "SymbolLibraryCache",
    "SymbolPin",
    "TrackSeg",
    "ViaItem",
    "ZoneSpec",
    "find_footprint_dir",
    "find_kicad_bin",
    "find_kicad_cli",
    "find_kicad_python",
    "find_kicad_share",
    "find_ngspice_dll",
    "find_symbol_dir",
    "parse_kicad_netlist",
    "resolve_stackup",
    "sym_pin_world",
]
