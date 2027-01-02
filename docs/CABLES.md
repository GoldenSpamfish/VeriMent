# Cables that move

A cable that crosses a moving joint breaks, catches on something or pulls its plug out. `env-cables` checks that before you build.

```bash
env-cables draft PROJECT      # a first cables.yaml, with a question mark for everything only you or a data sheet knows
env-cables missing PROJECT    # what moves, has wires, and isn't in the file
env-cables check PROJECT      # every cable in every pose. Add --only ID, --all to see what is good too
env-cables view PROJECT       # the 3D view under Analysis
env-cables rooms PROJECT      # the room each loop needs, as boxes for your own collision checks
env-cables format             # the format, with every kind of guide
```

The same check runs in `env-grade` and shows in Checks as "Cables that move".

## What you write

`cables.yaml` lies beside `system.yaml`. It names:
- **groups:** what moves together, and the axis or recorded run that moves it. Also what a person opens (`by_hand`) and what a robot picks up (`carried`). A group without any cable needs `nothing:` and the reason.
- **devices:** on which group each thing of the wiring view sits.
- **cables:** what they carry, every place they are held, and what is between two places: a free loop, a flat loop, a drag chain, a drum, turns round an axis, a spiral cable, or contact pins.

Hang places on a named part (`at: {part: Base_Plate, spot: [1, 0.5, 1]}`). Then they follow when the part is drawn again, and a part that is gone is reported.

## What is checked

| | Good when | How |
|---|---|---|
| Long enough | a tenth longer than the farthest pose needs, and not pulled | measured on the poses |
| Length as bought | the whole way fits into the piece you order | added up |
| Bend | nowhere tighter than the data sheet allows for moving use | solved |
| Twist | under the limit for each metre, whole turns counted | solved |
| Plugs | held before each plug, with 5 mm of slack behind | read from the file |
| Room | 3 mm to every drawn part, in every pose and every half second of a run | measured on the solved shape |
| Pinching | no two parts that move against each other close on it | the same |
| Other cables | 3 mm, or tied together | the same |
| Drag chain | two links before the bend at the far end, at most 60 % full, free length within its data | formula |
| Life | at least two years of strokes | strokes from the runs. Without data: a rough guess for the copper |
| Push on a sensor | within what you allow | solved, with an estimated stiffness |

**Good if what is assumed holds** means: a number has no data sheet. The worst bend is worked out again for a cable 2.5 times softer and stiffer, and the range is shown.

**It never passes in silence:** a device nobody placed, a harness between two groups without an entry, a moving group nobody spoke about, an entry with a number missing, a part with a motor or sensor in its name that the wiring view doesn't know.

## How the shape is found

A discrete elastic rod (Bergou and others, 2008): bending, twist, weight, fixed length, clamped at both ends, a surface it may lie on. It is followed from pose to pose, so it stays in the same kind of loop. `env_core/cable_rod.py`, about 10 ms a pose.

Tested against known answers in `tests/test_cables.py`: a held end that sags (1 %), the elastica pushed together by up to half (0.5 % in height, 2 % in force), a half circle (1 %), a hanging chain (1 %), and the twisting moment of 8.99 EI/L where a straight rod throws a loop (3 %).

## What it doesn't know

- Friction, and a cable that leans on a part: only surfaces you name with `rests_on` carry it. Everything else counts as touched.
- Wires that take a set, loops that swing when the machine brakes, what hands do.
- The stiffness of a real cable. Measure it: let 200 mm stick out of a vice, read how far the end drops, and set `ei` = weight for each mm x length⁴ / 8 / drop.
- Chains, drums and spiral cables come from formulas. The loop beside a drum isn't solved.
