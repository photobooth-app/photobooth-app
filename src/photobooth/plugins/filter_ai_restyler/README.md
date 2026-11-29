# AI Restyler

The AI Restyler is a built-in image filter plugin that transforms photos into
different visual styles while aiming to preserve the people, pose, and
composition in the original image. It can be used in the image processing
pipeline or offered as a filter users can choose in the gallery.

## Providers and models

Choose a provider in the plugin configuration. The provider settings are
selected with a discriminator, so only the settings for the active provider
are shown:

- **Replicate** — cloud inference using a Replicate API token.
- **fal.ai** — cloud inference using a fal.ai API key.
- **ComfyUI** — local inference using a ComfyUI API server and an API-format
  workflow.

Independent of the provider, select the model in **Common > Model**. The
models are predefined by the plugin and are not configurable:

| Model | Replicate | fal.ai | Reference images |
|---|---|---|---|
| **FLUX.1 Kontext Pro** (default) | `black-forest-labs/flux-kontext-pro` | `fal-ai/flux-pro/kontext` | no |
| **Nano Banana** | `google/nano-banana` | `fal-ai/nano-banana/edit` | yes |

Each model also defines the prompt additions that are sent with every style
(see below). On ComfyUI, the workflow defines which model runs; the selected
model only sets the prompt additions.

Cloud providers send the input image to that service and may charge for each
request. Make sure guests are informed when using a cloud provider. ComfyUI
can keep processing local, depending on how its server and models are hosted.

## Styles and previews

The plugin includes presets such as cartoon, anime, 3D animation, medieval,
renaissance, comic book, superhero, pop art, watercolor, pencil sketch, cyberpunk,
1920s, 1996 disposable camera, chibi, 8-bit RPG, kaleidoscope, elven fantasy,
and brick figures. Administrators can add, edit, or remove styles in
the plugin configuration. Each style has a name and a prompt description;
styles may also define a negative prompt for compatible ComfyUI workflows.
Restart the app after changing the style list.

Each style's prompt is a complete instruction, so styles can be tuned
independently. The prompt sent to the model is built in this order, with the
parts separated by blank lines:

1. the selected model's prompt prefixes (none for the current models)
2. the style's prompt
3. the selected model's prompt suffixes (keep people recognizable and keep the
   number of people and their expressions)
4. the selected model's reference prompt, if the style has reference images and
   the model supports them

### Reference images

A style can have up to three reference images (jpg, png, or webp) that are
sent along with the photo, so the model can copy their look. They are
downscaled like the photo, and changing a reference image invalidates cached
results. When a style has reference images, the model's reference prompt is
appended to the prompt so the model knows that the first image is the photo
and the others are style examples only.

- **Replicate / fal.ai** — the photo and the references are sent as one list.
  This needs a model that supports reference images (Nano Banana). With
  FLUX.1 Kontext Pro the request is rejected with an error before anything is
  sent.
- **ComfyUI** — each reference is uploaded and inserted at the workflow
  placeholders `{{reference_1}}` to `{{reference_3}}`. A workflow that uses a
  placeholder the style has no image for fails with an error; references
  without a matching placeholder are not uploaded and a warning is logged.
  As the provider uses one workflow for all styles, a workflow with reference
  placeholders only works with styles that have enough reference images.

Updated defaults do not replace saved style lists; update them in the plugin
configuration if you want to use the new prompts.

The plugin includes bundled preview images for most built-in styles. These
previews do not make provider requests. An administrator can set a custom
preview image for a style. A style with no preview image and no matching
bundled image displays the original photo.
Preview images are center-cropped to the photo's aspect ratio and converted to
RGB without resizing. Supply custom previews at the desired resolution.

## Common settings

The `common` configuration group contains:

- **Enabled** — turns on AI processing.
- **Model** — the predefined model used to restyle images.
- **Max input size** — maximum width or height sent to the provider; the
  result is resized to the original image dimensions.
- **Max concurrent requests** — limits simultaneous provider requests.
- **Cache max entries** — maximum number of cached results. Set to `0` to
  disable caching.
- **Add userselectable filter** — makes styles marked user-selectable
  available in the gallery.

Processed results are cached locally to avoid repeat requests for the same
image, prompt, and model.

## Replicate test result

Replicate was tested with this plugin. In that test, an image took about
**4 seconds** to render and cost approximately **$0.04**. This is an observed
result, not a performance or price guarantee; render time and cost vary with
the selected model, image, provider load, and current provider pricing.
