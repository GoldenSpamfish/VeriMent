"""Labels on a wiring drawing go where they cover nothing, and say so when they can't."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

import env_core

JS = Path(env_core.__file__).parent / "assets" / "labels.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")


def run(body: str):
    code = f"global.window={{}};require({json.dumps(str(JS))});const {{place,wrap}}=window.VMLabels;const line=(x0,y0,x1,y1,t,s)=>{{const o=[];const n=Math.hypot(x1-x0,y1-y0);for(let l=0;l<=n;l+=4)o.push([x0+(x1-x0)*l/n,y0+(y1-y0)*l/n,t,s==null?undefined:n-l]);return o;}};console.log(JSON.stringify((()=>{{{body}}})()))"
    return json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)


def test_the_nearest_spot_that_covers_nothing_wins() -> None:
    got = run("""const wires=line(50,-50,50,50);const parts=[{id:'p',box:[200,-10,260,10]}];
      const spots=[{n:'ahead',box:[10,-8,120,8],cost:0},{n:'on a part',box:[190,-8,280,8],cost:1},{n:'below',box:[60,10,170,26],cost:12},{n:'far',box:[60,60,170,76],cost:40}];
      const g=place(wires,parts,[{id:'a',spots}]).get('a');return [g.spot.n,g.clean]""")
    assert got == ["below", True]


def test_two_labels_make_room_for_each_other() -> None:
    got = run("""const A=[{n:0,box:[0,0,100,16],cost:0},{n:1,box:[0,20,100,36],cost:5}];const B=[{n:0,box:[50,0,150,16],cost:0}];
      const g=place([],[],[{id:'a',spots:A},{id:'b',spots:B}]);return [g.get('a').spot.n,g.get('b').spot.n,g.get('a').clean&&g.get('b').clean]""")
    assert got == [1, 0, True]


def test_a_shorter_arrow_doesnt_count_the_wire_it_gives_up() -> None:
    got = run("""const wires=[...line(0,0,200,0,'end',true),...line(230,-40,230,40)];
      const spots=[{n:'as drawn',box:[210,-8,320,8],cost:0,cut:['end',10]},{n:'shorter',box:[110,-8,220,8],cost:12,cut:['end',110]}];
      return place(wires,[],[{id:'e',spots}]).get('e').spot.n""")
    assert got == "shorter"


def test_with_no_room_a_number_is_used_and_an_optional_name_is_left_out() -> None:
    got = run("""const wires=[];for(let y=-60;y<=60;y+=8)wires.push(...line(0,y,400,y));const spots=[{n:'label',box:[10,-8,150,8],cost:0},{n:'number',tag:1,box:[10,-3,16,3],cost:75}];
      const g=place(wires,[],[{id:'a',spots},{id:'b',optional:true,spots:[{n:'x',box:[10,20,90,34],cost:0}]}]);return [g.get('a').spot.n,g.get('b').spot]""")
    assert got == ["number", None]


def test_long_text_breaks_evenly_and_never_after_to() -> None:
    assert run("return [wrap('To Emergency stop and Bed relay'),wrap('To fan'),wrap('Hotend')]") == [["To Emergency stop", "and Bed relay"], ["To fan"], ["Hotend"]]
