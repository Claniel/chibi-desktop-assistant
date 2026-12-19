# Character images: prompts for ChatGPT

A character is a few **sprite sheets** that an image model (for example ChatGPT) draws. A script then cuts them into frames.
To make **your own character**, replace the description line in the prompts below with yours.

## How it works

1. Make the main sheet, `sheet.png`, from your description. No image is attached for this one.
2. For every other sheet, **attach `sheet.png`** (and your reference art, if you have any) so the character stays the same.
3. Save the images with the file names from the table into `art/<name>/`, for example `art/miko/`.
4. Cut them into frames: `.venv\Scripts\python tools\slice_art.py <name>`. The frames go to `art/<name>/frames/`.
5. Create `art/<name>/character.json` with the name, the wake words, a color, the voice and the personality. Copy [pixie/character.json](pixie/character.json) as a template. Then pick the character from the right-click menu → „Герой“.

| File | Grid | What | Required |
|---|---|---|---|
| `sheet.png` | 3 × 2 | standing, blink, talking, listening, thinking, happy | yes |
| `walk.png` | 4 × 1 | walking to the left | no (without it she just bounces) |
| `listen.png` | 2 × 1 | listening + blink | no |
| `sleep.png` | 2 × 1 | sleeping: breathing in, breathing out | no |
| `peek.png` | 2 × 1 | peeking + blink (for "hide") | no |
| `dance.png` | 4 × 1 | dance | no |
| `sit.png` | 4 × 1 | sitting down, sitting, blink, waving | no |
| `wave.png` | 4 × 1 | greeting wave | no |
| `cheer.png` | 4 × 1 | happy jump | no |
| `hang.png` | 2 × 1 | hanging while you carry her with the mouse + blink | no |

**If something comes out wrong** (a frame cut off, a different size, or text in the picture), ask again with the same prompt.

**Background:** it must be one flat color (the script removes it), with no shadow under the feet.
If the model draws a glowing or gradient background anyway, add `"rematte": true` to `art/<name>/layout.json`.

**Sizes** are set in `art/<name>/layout.json`:
- `"sheet"`: a different order of the six cells of `sheet.png`, e.g. `["idle", "blink", "talk", "pout", "think", "happy"]`.
- `"stand"`: how tall the tallest frame of a sheet is compared with standing (sitting ≈ 0.83, sleeping ≈ 0.70). If she looks bigger or smaller in one animation, change the number and cut again.
- `"zoom"`: how much bigger she is on screen. Use it for a "big" version in `art/<name>_big/`.

## The character description

Replace this line in every prompt with your character (this one is Pixie):

```
a cute chibi anime girl with fluffy light sky-blue hair, a small golden crown, a small white cloud hair clip, big blue eyes, a white hoodie with light-blue sleeves and a small cloud print, light-blue shorts, white socks and light-blue-and-white sneakers
```

## 1. `sheet.png` – the main sheet (no image attached)

```
Create a sprite sheet of ONE character: a cute chibi anime girl with fluffy light sky-blue hair, a small golden crown, a small white cloud hair clip, big blue eyes, a white hoodie with light-blue sleeves and a small cloud print, light-blue shorts, white socks and light-blue-and-white sneakers. Clean outline, soft cel shading.
ONE image, landscape 1536x1024, 3 columns x 2 rows, plain flat solid grey-blue background (#8FA3B8), no gradient.
Same standing pose, front view, full body in every cell; only the face and small gestures change:
row 1: (1) calm neutral face, eyes open; (2) exactly the same but eyes closed (a blink); (3) exactly the same but mouth open, talking;
row 2: (4) listening, one hand cupped behind her ear; (5) thinking, one finger on her chin, looking up; (6) very happy, big smile, eyes closed, waving.
Same size and scale in every cell, nothing cropped, centered in each cell, feet on the same baseline. No text, no labels, no symbols, no grid lines, no ground shadow, no props.
```

For every prompt below, **attach `sheet.png`**. The first line is always:

```
Use the attached image as the exact character reference. Keep the same chibi proportions, art style, outline and colors.
```

## 2. `walk.png` – walking

```
ONE image, landscape 1536x1024: a walk cycle sprite sheet, 4 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She walks to the LEFT, side view, 4 frames of a smooth walk cycle: left foot forward, passing, right foot forward, passing.
Same size and scale in every frame, full body visible, nothing cropped, centered in each cell, feet on the same baseline. No text, no labels, no grid lines, no ground shadow.
```

## 3. `sleep.png` – sleeping

```
ONE image, square 1024x1024: a sprite sheet with 2 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She sleeps sitting on the floor, hugging her knees, head tilted to the side, eyes closed, peaceful: frame 1 – breathing in (shoulders slightly up); frame 2 – breathing out (shoulders slightly down, head a little lower).
Same size and scale in both frames, full body visible, nothing cropped, centered in each cell, the floor line at the same height. No text, no letters, no "z", no grid lines, no ground shadow, no props.
```

## 4. `hang.png` – hanging while carried

```
ONE image, square 1024x1024: a sprite sheet with 2 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She is being held up in the air by the back of her collar (do NOT draw the hand or anything holding her): her body hangs limp and straight down, arms and legs dangling loosely, feet pointing down and not touching the ground, hair hanging down, a slightly annoyed pouting face looking at the viewer. Frame 1 – eyes open, annoyed; frame 2 – exactly the same pose with eyes closed (a blink).
Same size and scale in both frames, full body visible, nothing cropped, centered in each cell. No text, no labels, no grid lines, no ground shadow, no props.
```

## 5. `peek.png` – peeking (for "hide")

```
ONE image, square 1024x1024: a sprite sheet with 2 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She is peeking out shyly, leaning her upper body to the LEFT as if looking around the edge of a wall on her right side, both hands held up near her face as if holding that edge. Do NOT draw the wall. Frame 1 – eyes open, curious; frame 2 – exactly the same pose with eyes closed (a blink).
Same size and scale in both frames, full body visible, nothing cropped, centered in each cell, feet on the same baseline. No text, no labels, no grid lines, no ground shadow, no props.
```

## 6. `dance.png` – dance

```
ONE image, landscape 1536x1024: a sprite sheet with 4 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
A cute, simple looping dance, front view: frame 1 – sways to the left with both hands up near her shoulders; frame 2 – both arms raised above her head, happy; frame 3 – sways to the right with hands near her shoulders; frame 4 – small hop with one arm up and a wink.
Same size and scale in every frame, full body visible, nothing cropped, centered in each cell, feet on the same baseline (except the small hop). No text, no labels, no motion lines, no grid lines, no ground shadow, no props.
```

## 7. `sit.png` – sitting down

```
ONE image, landscape 1536x1024: a sprite sheet with 4 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She sits down on the floor, front view: frame 1 – bending her knees, halfway down; frame 2 – sitting on the floor with knees together and hands on her lap, calm face; frame 3 – the same sitting pose with eyes closed (a blink); frame 4 – the same sitting pose, smiling and waving one hand.
Same size and scale in every frame, full body visible, nothing cropped, centered in each cell, the floor line at the same height in every frame. No text, no labels, no grid lines, no ground shadow, no chair, no props.
```

## 8. `wave.png` – greeting wave

```
ONE image, landscape 1536x1024: a sprite sheet with 4 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She greets with a wave, front view, standing: frame 1 – raising her right hand; frame 2 – hand up, tilted to the left, smiling; frame 3 – hand up, tilted to the right, smiling; frame 4 – hand lowering, gentle smile.
Same size and scale in every frame, full body visible, nothing cropped, centered in each cell, feet on the same baseline, the body stays in the same place (only the arm moves). No text, no labels, no grid lines, no ground shadow, no props.
```

## 9. `cheer.png` – happy jump

```
ONE image, landscape 1536x1024: a sprite sheet with 4 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
A happy little jump, front view: frame 1 – crouching slightly, fists near her chest, excited; frame 2 – jumping up with both arms raised, big smile, eyes closed; frame 3 – at the top of the jump, arms wide open; frame 4 – landing softly, knees slightly bent, smiling.
Same size and scale in every frame, full body visible, nothing cropped, centered in each cell, the ground line at the same height in every frame. No text, no labels, no grid lines, no ground shadow, no stars, no props.
```

## 10. `listen.png` – listening (optional; a nicer blink while she listens)

```
ONE image, square 1024x1024: a sprite sheet with 2 columns x 1 row, plain flat solid grey-blue background (#8FA3B8), no gradient.
She is listening carefully, front view, standing: one hand cupped behind her ear, head slightly tilted, curious attentive eyes. Frame 1 – eyes open; frame 2 – exactly the same pose with eyes closed (a blink).
Same size and scale in both frames, full body visible, nothing cropped, centered in each cell, feet on the same baseline. No text, no labels, no sound waves, no grid lines, no ground shadow, no props.
```

## A "big" version (optional)

The same assistant with normal proportions (not chibi). Put its images in `art/<name>_big/` with a `layout.json` that contains `"zoom": 1.5`.
The voice commands „стани голяма“ / „стани малка“ ("become big / small") switch between the two.
Use the same prompts and attach a full-body design image of the tall version. Replace "chibi" with "normal anime proportions, about 7 heads tall".
