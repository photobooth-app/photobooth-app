<!-- markdownlint-disable MD033 -->
<h1 align="center">
    <img src="assets/logo/logo-text-blue-transparent.png"
      width="154"
      alt="Photobooth-App">
</h1>

<p align="center">
  <a href="https://pypi.org/project/photobooth-app/">
    <img src="https://img.shields.io/pypi/v/photobooth-app"
      alt="PyPI">
  </a>
  <a
    href="https://github.com/photobooth-app/photobooth-app/actions/workflows/pytests.yml">
    <img src="https://github.com/photobooth-app/photobooth-app/actions/workflows/pytests.yml/badge.svg"
      alt="pytest">
  </a>
  <a href="https://codecov.io/gh/photobooth-app/photobooth-app">
    <img src="https://codecov.io/gh/photobooth-app/photobooth-app/branch/main/graph/badge.svg?token=SBB5DGX17V"
      alt="codecov">
  </a>
  <a href="https://crowdin.com/project/photobooth-app">
    <img src="https://badges.crowdin.net/photobooth-app/localized.svg"
      alt="crowdin">
  </a>
</p>

<p align="center">
  <strong>Build your own open-source photo booth.</strong><br>
  Start with a laptop and webcam or build a Raspberry Pi touchscreen booth.
</p>

<p align="center">
  <a href="https://photobooth-app.org/setup/installation">
    <strong>Installation</strong>
  </a> ·
  <a href="https://photobooth-app.org/">Documentation</a> ·
  <a href="https://photobooth-app.org/3dprintedphotobooth/">
    3D-printable cases
  </a> ·
  <a href="https://photobooth-app.org/tour/projects">
    Example projects
  </a>
</p>

<p align="center">
  <a href="https://photobooth-app.org/tour/screenshots">
    <img src="assets/screenshots/frontpage.png"
      width="640"
      alt="Photobooth-App live camera preview and capture buttons">
  </a>
</p>
<!-- markdownlint-enable MD033 -->

## Features

- **Live preview** — Guests can frame their shot on the home screen and adjust
  their pose throughout the countdown.
- **Capture modes** — Take photos, assemble collages, record videos or create
  animated GIFs, boomerangs and 3D wigglegrams.
- **Custom layouts** — [Add frames, text and backgrounds][layouts] for each
  event while keeping the original photos.
- **Gallery** — Guests can browse their shots and
  [print or email a copy][sharing] once you configure those options.

## Build your own

| Build | Hardware | Camera setup |
| --- | --- | --- |
| Desktop | Laptop and USB webcam | Use one camera for preview and photos. |
| Compact | Raspberry Pi, camera module and touchscreen | Mount the camera just above the screen in a [printed case][cases]. |
| DSLR | Supported DSLR and webcam | Webcam for preview, DSLR for stills. |
| [WiggleCam][wigglecam] | Four Pi cameras in the reference design | Capture one pose from multiple angles to create a 3D wigglegram. |

[Install Photobooth-App][install] on Raspberry Pi OS, Linux, Windows or macOS.
No camera yet? [Take a test photo][demo] with the virtual camera.

Before you build the enclosure, [check camera compatibility][cameras] and
compare the live preview with a saved photo. With two cameras, test the edges of
the frame so everyone in the preview makes it into the shot.

## Extend & customize

- [GPIO][gpio] — Wire a physical shutter button to a Raspberry Pi.
- [WLED][wled] — Show the countdown on an LED ring around the lens.
- [REST API][api] — Trigger a capture from an external controller or stream the
  preview to a second screen.

## Contributing & support

Photobooth-App uses Python and FastAPI for the backend and Vue 3 for the
[frontend][frontend]. The project is released under the [MIT license][license].

[Contribute code][contribute] · [Help translate][translate] ·
[Donate via PayPal][donate]

[layouts]: https://photobooth-app.org/setup/configuration/mediaprocessing
[sharing]: https://photobooth-app.org/setup/configuration/share_print
[cases]: https://photobooth-app.org/3dprintedphotobooth/
[wigglecam]: https://photobooth-app.org/wigglegramcamera/
[install]: https://photobooth-app.org/setup/installation
[demo]: https://photobooth-app.org/setup/installation#take-your-first-photo
[cameras]: https://photobooth-app.org/setup/configuration/camera_setup
[gpio]: https://photobooth-app.org/setup/configuration/gpio
[wled]: https://photobooth-app.org/setup/plugins/wled
[api]: https://photobooth-app.org/reference/api
[frontend]: https://github.com/photobooth-app/photobooth-frontend
[license]: LICENSE.md
[contribute]: CONTRIBUTING.md#setting-up-the-repo
[translate]: CONTRIBUTING.md#help-translate-the-app
[donate]: https://www.paypal.com/donate/?hosted_button_id=8255Y566TBNEC
