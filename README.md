<p align="center">
  <img src="docs/images/megalodonte-logo.png" width="180" alt="Megalodonte logo">
</p>

# Megalodonte Packaging

`megalodonte-packaging` is the shared Python library for native JavaFX installers. It owns the Gradle → application input → `jdeps`/`jlink` → `jpackage` pipeline, versioning, launcher profiles, and AppImage assembly. Application repositories keep only `packaging.toml` and a thin command adapter; they do not copy packaging algorithms.

The [codebase guide](docs/CODEBASE.md) maps each Python module to its responsibility and public API.

## Supported hosts and outputs

| Build host | Outputs | Required tools |
| --- | --- | --- |
| Linux | AppImage, DEB, Flatpak, application image | Python 3.11+, JDK with JMODs, matching JavaFX SDK; AppImage needs `appimagetool`, DEB needs `fakeroot`, Flatpak needs `flatpak` and `flatpak-builder` |
| Windows | MSI, MSIX | Python 3.11+, JDK with JMODs, matching JavaFX SDK, WiX Toolset for MSI; MSIX needs `makeappx` (Windows SDK) or `makemsix` |

Cross-packaging is not supported. The JavaFX SDK version must match the application's `packaging.toml`. The library has no Python runtime dependencies.

MSIX is produced from the native Windows application image, without an intermediate MSI or `msiextract`. On a non-Windows host, `build msix --app-image DIR` packs an existing Windows application image with `makemsix` or `makeappx`; it does not cross-build the runtime. [The configuration reference](docs/CONFIGURATION.md#microsoft-store-identity) describes how to build `makemsix` on Linux.

The application repository needs a `packaging.toml` and a build that produces the configured application JAR or distribution. A Gradle wrapper (`gradlew` on Linux or `gradlew.bat` on Windows) must be in the application root or an ancestor directory. Set `JAVA_HOME` to a complete JDK and configure the JavaFX SDK through `javafx.sdk` or `JAVAFX_MODULES_HOME` as described in the [configuration reference](docs/CONFIGURATION.md). Flatpak builds also require an existing manifest declared in `packaging.toml`.

## Workspace use

### Install

Requires Python 3.11 or later. Install the `megalodonte-package` command once with [pipx](https://pipx.pypa.io/), from the root of this checkout:

```sh
sudo apt install pipx
pipx install --editable .
pipx ensurepath
```

Restart the terminal if `~/.local/bin` was newly added to `PATH`, then check with `megalodonte-package --help`. The editable installation picks up source changes automatically; run `pipx reinstall megalodonte-packaging` only when entry points or metadata change.

Do not run `python -m pip install` with the system Python on Debian or Ubuntu: it fails with `externally-managed-environment` (PEP 668). A virtual environment works too (`python3 -m venv .venv && .venv/bin/pip install -e .`), but the command is then available only while that environment is active.

Generated projects run the library through `scripts/package.py`. Inside the `megalodonte-world` workspace it loads `framework/megalodonte-packaging/src` directly and needs no installation. Elsewhere it uses the directory in `MEGALODONTE_PACKAGING_HOME`, or the `megalodonte-package` command installed above.

### Run

From any application repository with `packaging.toml`:

```sh
megalodonte-package --project . show
megalodonte-package --project . build appimage --run
megalodonte-package --project . build deb
megalodonte-package --project . build msi --dry-run --platform windows
megalodonte-package --project . build msix --dry-run --platform windows
megalodonte-package --project . build msix --app-image /path/to/windows-app-image
megalodonte-package --project . build msix --app-image /path/to/windows-app-image --refresh-app
```

Use an absolute application path from any working directory:

```sh
megalodonte-package --project /path/to/application show
megalodonte-package --project /path/to/application build deb
```

`show` prints the library version, implementation path and resolved application metadata. It does not expose credentials.

## Commands and options

```sh
megalodonte-package --project . build appimage --run
megalodonte-package --project . build app-image
megalodonte-package --project . build deb
megalodonte-package --project . build msi
megalodonte-package --project . build msi --profile store
megalodonte-package --project . build msix
megalodonte-package --project . build msix --app-image /path/to/windows-app-image
megalodonte-package --project . build msix --app-image /path/to/windows-app-image --refresh-app
megalodonte-package --project . build flatpak --install-flatpak
megalodonte-package --project . version patch
megalodonte-package --project . version release 1.2.0
```

Profiles must be declared by the application. `--dry-run` prints commands without building, deleting files or reading credentials. `--platform windows|linux` is available only with `--dry-run`. `--skip-build` reuses a Gradle output; `--smoke-test` briefly launches the generated runtime; `--keep-work` retains staging. `--open` opens the output directory outside CI. `--run` launches an AppImage and writes `dist/appimage-run.log`. `--install-flatpak` explicitly allows local installation; the default only builds. `--app-image` is available only for `msix` and packs an existing Windows application image instead of building a new one. `--refresh-app` rebuilds the application JARs and replaces `app/` in that image while keeping its Windows runtime and launcher; see [reusing a Windows application image](docs/CONFIGURATION.md#reusing-a-windows-application-image).

`version patch` increments `appPatch` in the application's `gradle.properties`. `version release X.Y.Z` sets `appVersion` and resets `appPatch` to zero in that file.

## FAQ

### Do I need to install the JavaFX modules? When?

You do not need an external JavaFX SDK merely to develop or run a Gradle-based
Megalodonte application. The OpenJFX Gradle plugin can resolve JavaFX and its
platform-native artifacts as regular dependencies, and `megalodonte dev`
configures their JVM module path automatically.

You do need a matching external JavaFX SDK when this package **builds** an
application image or installer. `jlink` and `jpackage` consume the SDK's modular
JARs and native files to create a self-contained runtime. Point `javafx.sdk` in
`packaging.toml` to that SDK, or set `JAVAFX_MODULES_HOME` (not
`JAVAFX_MODULES`). A computer that only runs the resulting AppImage, DEB or MSI
does not need either setting because the required JavaFX modules are already in
the packaged runtime.

## Configuration

An application owns `packaging.toml` (`schema_version = 1`). It declares its name, main class, build mode, JavaFX version, icons, runtime modules, native exclusions, package metadata and optional profiles. Version and vendor can also come from `gradle.properties`. See [the configuration reference](docs/CONFIGURATION.md) and [migration notes](docs/MIGRATION.md).

For MSIX, declare `[microsoft_store]` with the product identity. The packer copies the `microsoft_store.logo` (or a PNG application icon) into the five Microsoft Store asset names and writes `AppxManifest.xml` from those declared values.

```python
from pathlib import Path
from megalodonte_packaging import Packager, load_config

config = load_config(Path('/path/to/application'))
output = Packager(config).package('msi')
```

The pipeline accepts a fat JAR or a distribution with separate dependency JARs. JavaFX and the linked runtime stay separate from the application input. Ambiguous application JAR selection fails explicitly; source, documentation and test JARs are excluded. `.env` is never copied into the installer.

Staging is confined to `.packaging/<kind>-<profile>/` under the application root. Outputs go to `dist/`; building one format does not remove the others. Rebuilding the same installer replaces that file. An existing application-image directory must be removed explicitly. Failures keep staging for diagnosis.

For MSI, the three-field installer version maps `major.minor.micro` plus an optional patch to `major.minor.(micro*1000+patch)`. The business version and file name retain the original application version. Applications can override `windows.installer_version` when needed. MSIX uses four components, `major.minor.micro.patch`, each at most 65535, because that is the only format the Store accepts.

## Continuous integration

The reusable [JavaFX package workflow](.github/workflows/package-javafx.yml) defines DEB, MSI and MSIX jobs on GitHub-hosted Linux and Windows runners. Its AppImage job uses the `appimage` runner label, which requires an available runner with that label. Applications call the workflow from their own repository; `MEGALODONTE_PACKAGING_SOURCE` can point to a pinned Git revision or a published wheel. Without that variable, the workflow installs this repository's `main` branch. The workflow uses the WiX version available on the Windows runner, avoiding a downgrade of an already installed toolset, and locates `makeappx` in the installed Windows SDK for MSIX. See [GitHub Actions integration](docs/GITHUB_ACTIONS.md).

## Tests

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

Tests cover configuration, Windows/Linux command construction, staging, classpaths, native libraries, versions, redaction and output preservation. They do not install applications or use real credentials.

## License

This project is licensed under the [MIT License](LICENSE).
