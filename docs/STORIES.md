# Writing a story

A story is a text file of scenes. The bridge plays it: it says the lines, runs the toys, watches Diara and goes to
the next scene depending on what he does. Nothing is made up while playing. There is no limit on how much you write.

To add one: copy the whole text, then *Stories → Add a copied story*. The bridge checks it at once and names every
mistake with its line number.

## The shape

    title: Name of the story
    about: one line about it
    needs: vibe, zap, magic wand
    refusal: 2
    refused: The line said when he refuses.
    came: his-own-end
    close: Said when he tells you he is close. || Another version.

    [start]
    task: What to do, with what, until when.
    ready hands-up
    say tease: A line.
    -> next

    [next]
    ...
    end

The first scene plays first. Scene names are yours. Every scene ends with `-> scene`, `end`, an `ask`, or a `wait`
that has `time ->`. `needs`, `about`, `refusal` (debt for a refusal, 1 if left out), `refused`, `came` and `close` are optional.

**Close:** Diara can press B2 once at any moment nothing else waits for it. Everything goes off for 12 to 20 seconds and
climbs back, but only to 70 % of where it was too much; that top comes back slowly (3 a minute). The scene goes on
meanwhile, so lines and zaps still come. The line from `close:` is said, if there is one. A story's own
`on press -> edge` works as before, and teaches the same top when `[edge]` has a `level all 0`. In a scene where
`on press` leads to the `came` scene (or `[down]`), nothing is held back any more: there he may come.

**Finishing early:** Diara can press B2 three times, or say "I came", at any moment. Everything goes off at once and the
story goes on at the scene named in `came:`. Write that scene for exactly this: he came without your word. Without
`came:` it uses a scene called `[down]`, with all toys kept off; without that too, a short kind line ends it.

Lines that start with # are notes.

## Commands

| Write | What happens |
|---|---|
| `task: text` | Says what to do and keeps it on the screen, large. One plain sentence or two: what, with what, until when. |
| `say TONE: text` | Says a line. Tones: tease, praise, scold, command, neutral, and soft: close, slow and quiet. |
| `say tease: Such a good {zap} toy.` | The zap comes in the middle of the line. `{zap 60}` sets its strength. |
| `voice vibe: text` | The line is heard and felt as vibration at once. `voice vibe soft: text` sets the tone. |
| `level NAME 40` | Sets a strength, until something changes it. 0 is off. |
| `climb NAME 20 to 70 to the end` | Grows (or falls) until this scene ends, however long the voice takes. `in 60` instead of `to the end` means 60 seconds. Works for `zaps` too. |
| `pattern NAME Tide` | Changes how it feels. On every toy: Steady, Pulse, Breathing, Heartbeat, Tide, Wave, Soothe, Rub, Storm. |
| `zap 30` | One zap, now, while the scene goes on. |
| `zaps 3 at 40 in 60` | Three zaps at moments nobody knows, within the next 60 seconds of this scene. |
| `punish 50: reason` | A zap that always arrives. The scene waits for it. |
| `debt 2: reason` | Adds debt. A minus takes some off. |
| `wait 20` | Nothing new for 20 seconds. `wait 8 to 20` waits a random time in between. |
| `say tease: One line. \|\| Another one.` | Several versions: each time another one is said. |
| `wait 20: left -> a, right -> b, time -> c` | Waits for him, up to 20 seconds. |
| `on moved -> caught` | From here to the end of the scene: whenever this happens, go there at once. |
| `ask: Question? \| yes -> a, no -> b` | He answers with button two. Yes or no only. `none -> c` is for no answer. |
| `ready hands-up` | Waits until he presses button two, then remembers how he lies. |
| `-> a` | Goes to a scene. `-> a \| b \| c` picks one by chance, so no two evenings are the same. |
| `max 3 -> other` | This scene plays at most 3 times, then `other` plays instead. |
| `try: a few words` | Marks a scene as an experiment. The words are how he is asked about it afterwards. |
| `mix 2 -> next` | Plays two of the experiments here, untried ones first and never one he didn't want again, then goes to `next`. An experiment ends with `->` back to this scene. |
| `refuse -> other` | Where a refusal leads. Without it, the scene's own way out. |
| `breath 90 plus 10 per debt up to 240: climb all 40 to 100, zaps 8 at 50, squirm 40` | He pays with held breath: he holds button two for as long as he holds his breath. Only then do the clock, the climb and the zaps run; in between the strength stays. `squirm` zaps moving legs. Paying clears his debt. Letting go to breathe never sets anything off, and no line shames him for it. |
| `taunt TONE: text` | For `breath`: a line said while he holds. Write as many as you like. |
| `hurry TONE: text` | For `breath`: a line said while he breathes. |
| `recall 25 to 100 to the end` | Brings back the mix he pulled the ring for (button three), and lets it grow. `recall 60` holds it. |
| `if kept -> a, else -> b` | `kept`: he pulled the ring at least once. `clean`: his hands never came down against the rules. |
| `listen please, yes sir` | The words the event `said` waits for in this scene. |
| `end` | The story is over: everything goes off, and he says whether he liked it. |

NAME is a place (tip, base, balls, ring, inside), a group (vibe, estim) or all. The bridge knows what sits where.

**Strengths are 1 to 100 inside his own range.** For e-stim, 1 is where he first feels it, 50 is where it is good and
100 is the most he wants. For a zap, 1 already stings and 100 is his highest setting.

## What can be noticed

| Event | Meaning | Works in |
|---|---|---|
| `moved` | He left the position: a hand came down, he got up, or his arms came off the hook | after any `ready` position |
| `left`, `right` | Only that hand was lowered: his way to choose | hands-up |
| `fidget` | He isn't lying still | hands-up, kneel, flat |
| `press` | A short press of button two, for example "I'm close" | always |
| `tug` | A pull on the cuffs (button three) | always |
| `legs` | His legs squirm (button four on the thigh) | always |
| `said` | He says one of the words after `listen` | always, with the microphone on |
| `loud` | A moan, or any loud sound | always, with the microphone on |

Positions for `ready`: `hands-up` (lying, a button in each hand), `kneel` (button four on the shin), `flat` (button
four on the thigh), `hook` (standing, arms up, button three between the cuffs over a hook). `ready press` only waits
for button two.

Nobody can see what he does with a wand, an onahole or any other toy without a button. Say how long, and use `wait`;
or have him press when it is done.

## What the check insists on

- Every scene can be reached and left, and every circle has a `max`, so a story always ends.
- Before he has to do something, a `task:` in that scene says it. Teasing comes after the instruction.
- The task names what it waits for: "left hand", "right hand", "press" or "pull".
- `wait 20: ... time -> scene` leaves the scene, so it is its last line. In between, write only `wait 20`.
- `moved`, `left`, `right` and `fidget` need a `ready` position first. After `moved`, `left` or `right` he is out of
  position: give a `task:` and `ready` again before using them.
- One line is at most 340 characters. Use as many lines as you like.

A pull on button three that the scene doesn't wait for means "I like this": it is noted, and nothing happens.

Always there, without writing it: button two held for two seconds refuses (not during `breath`), button one held stops everything, and a
lost button pauses.
