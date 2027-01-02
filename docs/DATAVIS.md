# Showing results

**A 3D simulation is shown in 3D**, as a model the person can turn, zoom, cut and click. Not as a picture of one.
A 2D simulation may be shown flat or standing in the 3D scene, whichever explains it better.
A line chart is for what really has one input: time, frequency, a trade-off. It stands beside the model.

Don't write plotting code for a solved field, and don't hand over PNGs of one. Use the methods below. See them all with made-up data:

```bash
env-results --demo demo.html
```

| Question | Method in `env_core/results3d.py` | Notes |
|---|---|---|
| Where is the stress, how far does it bend? | `body(fields=[field(...)], disp=...)`, `peaks()` | Numbered pins on the highest spots. Bending drawn larger, with a slider. `limit` marks what is over in magenta |
| How does it vibrate? | `modes()` with `scene(cases=[...], swing=True)` | One card for each vibration in plain words: what moves, and whether it matters. Gray stays still, red moves most. Put the response curve beside it: the chosen vibration is marked in it |
| How does the air or water go? | `flow_lines()` | Streaks run at the solved speed, slow air faint, fast air strong. Few, well placed paths, 10 to 20 for each stream, started where the flow enters. Leave the part plain: pressure on it is a result of its own |
| How fast is it in one plane? | `cut()` | Stands at its true place. Off at first, with a tick box |
| How hot is a circuit board? | `board()` | The real board: every part in its shape, pads and print, each part in its own temperature. Never a bare colored plane |
| How hot is a plate or housing? | `tiles()`, or `body()` with a field | Several states as fields of one body: hover, full power, after ten seconds |
| How well does an antenna, speaker or lamp reach? | `pattern()` | Further out means stronger. Draw the product inside it |
| What does a contact do? | `states()` | Sticks, slips or lifts off, one color each. Also for which side a face is milled from |
| Is the new one better? | two scenes with the same `group` | The view stays when you switch. Give both the same color range, or the comparison lies |
| Where does the fan work? Where does it resonate? What is the best angle? | `chart()`, `meet()` | Good range as a band, limits as lines, the crossing named |
| How does a cable move with the machine, where does it bend too tight? | `env-cables view`, or `soft()` in `env_core/cable_view.py` for any run | A tube that bends while the run plays. The color is the allowed radius divided by the one it has, with the limit marked |
| How does a machine move, what hits what? | `kind: play` (`env_core/play.py`) | Recorded motion of the real parts |

Half models: `from_vtk(..., mirror="y")`, `flow_lines(mirror="y")`. Too many triangles: `slim()`, which keeps the shape and carries the values over. Aim for 50,000 triangles a body and 5 MB a page.

## Into the workbench

```python
from env_core import results_view
results_view.write_view(project, "air", "Air round the drone", [scene1, scene2], summary="One sentence.", more=[...])
```

This writes `views/air.html` and `views/air.yaml`, under Analysis. Solver output that already has `*_scene3d.json` files: `env-results OUT_FOLDER --view air --title "Air round the drone"`.

- **First scene:** the one that answers the question. One headline number with its limit.
- **Words:** two sentences on what to look at. The rest goes into `more`, folded.
- **Keep the solved data** until the 3D view is made: mesh, field and displacement as one small `.npz`.
- **Look at it** at 1200 and at 390 px wide, in a light and a dark theme, before you show it.

## Where these come from
Quadrinator: numbered stress peaks, exaggerated bending, contact states, the same view before and after, the fan's working point, and the Shaper tab (`modes`). Drone Factory: streaks of air, antenna patterns, several states on one board.
When a project makes a new kind of view that took real effort, add it here as a function with an example in `demo()`.
