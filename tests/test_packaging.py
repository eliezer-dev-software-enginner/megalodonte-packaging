import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from megalodonte_packaging import load_config, Packager
from megalodonte_packaging.cli import main, bump_version


class PackagingTests(unittest.TestCase):
    BASE_CONFIG = '''schema_version = 1
[app]
name = "Sample"
version = "1.2.3"
main_class = "example.Main"
version_property = "example.version"
[javafx]
sdk = "sdk"
[runtime]
modules = ["javafx.controls", "jdk.charsets"]
exclude_natives = ["jfxwebkit.dll"]
[profiles.store]
java_options = ["-Dexample.store=true"]
'''

    def setUp(self):
        test_root = Path(__file__).resolve().parents[1] / "build/test-temp"
        test_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_root)
        self.root = Path(self.temp.name)
        (self.root / "packaging.toml").write_text(self.BASE_CONFIG, encoding="utf-8")
        self.jdk = self.root / "jdk"
        (self.jdk / "bin").mkdir(parents=True)
        (self.jdk / "jmods").mkdir()
        for name in ("java", "jlink", "jpackage", "jdeps"):
            (self.jdk / "bin" / name).touch()
            (self.jdk / "bin" / (name + ".exe")).touch()
        (self.root / "sdk/lib").mkdir(parents=True)
        (self.root / "sdk/lib/javafx.controls.jar").touch()
        self.env = patch.dict(os.environ, {"JAVA_HOME": str(self.jdk)}, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def jar(self, relative="build/libs/sample.jar", manifest="Manifest-Version: 1.0\r\n\r\n"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as jar:
            jar.writestr("META-INF/MANIFEST.MF", manifest)
            jar.writestr("example/Main.class", b"placeholder")
        return path

    def builder(self, platform="windows", profile="default"):
        return Packager(load_config(self.root), profile, platform)

    def configure_msix(self, name="Sample", description=None, identity="Example.Sample",
                       publisher="CN=11111111-1111-1111-1111-111111111111",
                       display="Example Company", language="pt-BR"):
        text = self.BASE_CONFIG
        if name != "Sample":
            text = text.replace('name = "Sample"', f'name = "{name}"')
        if description is not None:
            text = text.replace('main_class = "example.Main"',
                                f'main_class = "example.Main"\ndescription = "{description}"')
        (self.root / "icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        text += ('\n[microsoft_store]\n'
                 f'identity_name = "{identity}"\n'
                 f'publisher = "{publisher}"\n'
                 f'publisher_display_name = "{display}"\n'
                 'logo = "icon.png"\n'
                 f'language = "{language}"\n')
        (self.root / "packaging.toml").write_text(text, encoding="utf-8")

    def test_ci_disables_local_composite_builds_on_both_platforms(self):
        with patch.dict(os.environ, {"ORG_GRADLE_PROJECT_useLocalSources": "false"}):
            for platform in ("windows", "linux"):
                self.assertIn("-PuseLocalSources=false", self.builder(platform).gradle_command())

    def test_identity_versions_and_profiles(self):
        builder = self.builder(profile="store")
        (self.root / "gradle.properties").write_text("appVersion=9.9.9\nappPatch=2\n")
        config = load_config(self.root)
        self.assertEqual(config.version, "1.2.3.2")
        self.assertEqual(config.installer_version("msi"), "1.2.3002")
        self.assertEqual(config.installer_version("deb"), "1.2.3.2")
        cmd = builder.jpackage_command(builder.workspace("msi"), "msi")
        self.assertIn("-Dexample.store=true", cmd)
        self.assertIn("--win-upgrade-uuid", cmd)
        self.assertEqual(self.builder().config.upgrade_uuid, self.builder().config.upgrade_uuid)
        with self.assertRaises(ValueError):
            self.builder(profile="unknown")

    def test_classpath_manifest_and_isolated_input(self):
        path = self.root / "packaging.toml"
        path.write_text(path.read_text() + '\n[build]\nmode="classpath"\njar="build/libs/sample.jar"\ndependencies="build/dependencies/*.jar"\n')
        self.jar(manifest="Manifest-Version: 1.0\r\nClass-Path: old.jar\r\n\r\n")
        self.jar("build/dependencies/library with spaces.jar")
        self.jar("build/dependencies/javafx-controls-25.0.1-win.jar")
        builder = self.builder()
        work = builder.workspace("msi")
        builder.prepare_input(work)
        self.assertEqual({p.name for p in (work / "input").iterdir()}, {"app.jar", "library with spaces.jar"})
        with zipfile.ZipFile(work / "input/app.jar") as jar:
            manifest = jar.read("META-INF/MANIFEST.MF").decode()
        self.assertIn("library%20with%20spaces.jar", manifest)
        self.assertNotIn("old.jar", manifest)
        self.assertNotIn("javafx", manifest)
        command = builder.jpackage_command(work, "msi")
        self.assertEqual(command[command.index("--input") + 1], str(work / "input"))
        self.assertEqual(command[command.index("--runtime-image") + 1], str(work / "runtime"))

    def test_ambiguous_jars_are_rejected(self):
        self.jar()
        self.jar("build/libs/sample-sources.jar")
        self.assertEqual(self.builder().find_jar().name, "sample.jar")
        self.jar("build/libs/another.jar")
        with self.assertRaises(ValueError):
            self.builder().find_jar()

    def test_paths_and_cleanup_never_escape_project(self):
        builder = self.builder()
        for path in ("../outside", "."):
            with self.assertRaises(ValueError):
                builder.config.path(path)
        keep = self.root / "dist/old.deb"
        keep.parent.mkdir(); keep.write_text("keep")
        with self.assertRaises(ValueError):
            builder.remove_workspace(keep.parent)
        work = builder.workspace("msi")
        work.mkdir(parents=True)
        builder.remove_workspace(work)
        self.assertEqual(keep.read_text(), "keep")

    def test_dry_run_never_executes_or_reads_secrets(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), patch("subprocess.run", side_effect=AssertionError("must not run")):
            result = main(["--project", str(self.root), "build", "deb", "--dry-run", "--platform", "linux"])
        self.assertEqual(result, 0)
        commands = json.loads(stdout.getvalue())
        self.assertIn("--linux-package-name", commands["jpackage"])
        self.assertFalse((self.root / ".packaging").exists())

    def test_runtime_secrets_cannot_be_embedded_by_environment_properties(self):
        (self.root / ".env").write_text("SECRET_KEY='local secret'\n")
        manifest=self.root / "packaging.toml"
        manifest.write_text(manifest.read_text()+"\n[[runtime.environment_properties]]\nenvironment='SECRET_KEY'\nproperty='example.password'\n")
        with self.assertRaises(ValueError):
            load_config(self.root)
        manifest.write_text(manifest.read_text().split("\n[[runtime.environment_properties]]")[0])
        self.jar()
        work = self.builder().workspace("msi")
        self.builder().prepare_input(work)
        self.assertFalse((work / "input/.env").exists())

    def test_windows_and_linux_natives_are_copied_separately(self):
        builder = self.builder()
        work = builder.workspace("msi")
        (work / "javafx/bin").mkdir(parents=True)
        (work / "javafx/bin/glass.dll").touch()
        (work / "javafx/bin/jfxwebkit.dll").touch()
        builder.copy_natives(work)
        self.assertTrue((work / "runtime/bin/glass.dll").exists())
        self.assertFalse((work / "runtime/bin/jfxwebkit.dll").exists())
        linux = self.builder(platform="linux")
        work = linux.workspace("deb")
        (work / "javafx/lib").mkdir(parents=True)
        (work / "javafx/lib/libglass.so").touch()
        linux.copy_natives(work)
        self.assertTrue((work / "runtime/lib/libglass.so").exists())

    def test_pipeline_keeps_other_outputs_and_uses_expected_paths(self):
        self.jar()
        builder = self.builder(platform="linux")
        keep = self.root / "dist/old.msi"
        keep.parent.mkdir(); keep.write_text("keep")
        def run(command, **kwargs):
            name = Path(command[0]).name
            if name == "jdeps":
                return subprocess.CompletedProcess(command, 0, "java.base,java.sql\n", "")
            if name == "jlink":
                output = Path(command[command.index("--output") + 1]); output.mkdir()
                self.assertIn("java.sql", command[command.index("--add-modules") + 1])
            if name == "jpackage":
                output = Path(command[command.index("--dest") + 1]); (output / "sample.deb").write_text("installer")
            return subprocess.CompletedProcess(command, 0)
        with patch.object(builder, "run", side_effect=run):
            output = builder.package("deb", skip_build=True)
        self.assertEqual(output.name, "Sample-1.2.3.deb")
        self.assertEqual(keep.read_text(), "keep")
        self.assertFalse(builder.workspace("deb").exists())

    def test_appimage_uses_shared_pipeline_and_replaces_only_its_output(self):
        self.jar()
        icon = self.root / "icon.svg"
        icon.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        tool = self.root / "appimagetool"
        tool.touch()
        with (self.root / "packaging.toml").open("a") as stream:
            stream.write('\n[build]\nmode="distribution"\njar="build/libs/sample.jar"\n'
                         '[appimage_fixture]\n')
        config = self.root / "packaging.toml"
        config.write_text(config.read_text().replace('[appimage_fixture]', '').replace(
            'main_class = "example.Main"', 'main_class = "example.Main"\nicon_linux = "icon.svg"'))
        builder = self.builder(platform="linux")
        def run(command, **kwargs):
            name = Path(command[0]).name
            if name == "jdeps":
                return subprocess.CompletedProcess(command, 0, "java.base\n", "")
            if name == "jlink":
                Path(command[command.index("--output") + 1]).mkdir()
            if name == "jpackage":
                image = Path(command[command.index("--dest") + 1]) / "Sample"
                (image / "bin").mkdir(parents=True)
                (image / "bin/Sample").touch()
            if name == "appimagetool":
                profile = "store" if "appimage-store" in Path(command[-2]).parts else "default"
                Path(command[-1]).write_text(profile)
            return subprocess.CompletedProcess(command, 0)
        with patch.dict(os.environ, {"APPIMAGETOOL": str(tool)}), patch.object(builder, "run", side_effect=run):
            first = builder.package("appimage", skip_build=True)
            self.assertEqual(first.name, "Sample-1.2.3-" + __import__("platform").machine() + ".AppImage")
            self.assertEqual(first.read_text(), "default")
            second = builder.package("appimage", skip_build=True)
            self.assertEqual(second, first)
            self.assertFalse(builder.workspace("appimage").exists())
            store_builder = self.builder(platform="linux", profile="store")
            with patch.object(store_builder, "run", side_effect=run):
                store = store_builder.package("appimage", skip_build=True)
            self.assertEqual(store.name, "Sample-1.2.3-store-" + __import__("platform").machine() + ".AppImage")
            self.assertEqual(first.read_text(), "default")
            self.assertEqual(store.read_text(), "store")
            self.assertTrue(store.is_file())

    def test_version_bump_preserves_other_properties_and_comments(self):
        (self.root / "gradle.properties").write_text("# keep\nappVersion=1.2.3\nappPatch=0\nappName=sample\n")
        with contextlib.redirect_stdout(io.StringIO()):
            bump_version(self.root, "patch")
            self.assertIn("appPatch=1", (self.root / "gradle.properties").read_text())
            bump_version(self.root, "release", "1.2.4")
        text = (self.root / "gradle.properties").read_text()
        self.assertIn("# keep", text); self.assertIn("appName=sample", text); self.assertIn("appVersion=1.2.4", text)
        with self.assertRaises(ValueError):
            bump_version(self.root, "release", "bad")

    def test_host_mismatch_fails_before_build(self):
        with self.assertRaises(ValueError):
            self.builder(platform="windows").preflight("deb")
        with self.assertRaises(ValueError):
            self.builder(platform="linux").preflight("msi")

    def test_unknown_configuration_keys_are_rejected(self):
        path = self.root / "packaging.toml"
        path.write_text(path.read_text() + '\n[windows]\nupgrad_uuid="typo"\n')
        with self.assertRaisesRegex(ValueError, "windows"):
            load_config(self.root)

    def test_msi_version_order_across_patch_and_next_release(self):
        original = self.root / "packaging.toml"
        (self.root / "gradle.properties").write_text("appPatch=999\n")
        patched = tuple(map(int, load_config(self.root).installer_version("msi").split(".")))
        original.write_text(original.read_text().replace('version = "1.2.3"', 'version = "1.2.4"'))
        (self.root / "gradle.properties").write_text("appPatch=0\n")
        released = tuple(map(int, load_config(self.root).installer_version("msi").split(".")))
        self.assertGreater(released, patched)

    def test_updater_rejects_missing_class_before_packaging(self):
        path = self.root / "packaging.toml"
        path.write_text(path.read_text() + '\n[profiles.updater]\nlauncher_name="Updater"\nlauncher_class="missing.Updater"\n')
        self.jar()
        builder = self.builder(platform="linux", profile="updater")
        with self.assertRaisesRegex(ValueError, "launcher class"):
            builder.package("deb", skip_build=True)

    def test_failed_subprocess_does_not_disclose_command_secrets(self):
        builder = self.builder()
        command = [builder.tool("jpackage"), "--java-options", "-Dpassword=not-for-logs"]
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, command)):
            with self.assertRaises(RuntimeError) as raised:
                builder.run(command)
        self.assertNotIn("not-for-logs", str(raised.exception))

    def test_msix_version_uses_four_components_and_store_identity(self):
        self.configure_msix()
        (self.root / "gradle.properties").write_text("appPatch=7\n")
        config = load_config(self.root)
        self.assertEqual(config.msix_version, "1.2.3.7")
        manifest = self.builder(platform="windows").msix_manifest("Sample.exe")
        self.assertIn('Name="Example.Sample"', manifest)
        self.assertIn('Publisher="CN=11111111-1111-1111-1111-111111111111"', manifest)
        self.assertIn('Version="1.2.3.7"', manifest)
        self.assertIn('ProcessorArchitecture="x64"', manifest)
        self.assertIn("<PublisherDisplayName>Example Company</PublisherDisplayName>", manifest)
        self.assertIn('<Resource Language="pt-BR" />', manifest)
        self.assertIn('Executable="Sample.exe"', manifest)
        self.assertIn('EntryPoint="Windows.FullTrustApplication"', manifest)
        self.assertIn('<rescap:Capability Name="runFullTrust" />', manifest)

    def test_msix_manifest_escapes_xml_values(self):
        self.configure_msix(name="Fish & Chips <Demo>", display="A & B <Store>")
        manifest = self.builder(platform="windows").msix_manifest("App.exe")
        self.assertIn("<DisplayName>Fish &amp; Chips &lt;Demo&gt;</DisplayName>", manifest)
        self.assertIn("<PublisherDisplayName>A &amp; B &lt;Store&gt;</PublisherDisplayName>", manifest)
        self.assertIn('Description="Fish &amp; Chips &lt;Demo&gt;"', manifest)

    def test_msix_section_is_validated(self):
        self.configure_msix(identity="bad name")
        with self.assertRaisesRegex(ValueError, "identity_name"):
            load_config(self.root)
        self.configure_msix(publisher="not-a-distinguished-name")
        with self.assertRaisesRegex(ValueError, "publisher"):
            load_config(self.root)

    def test_msix_packer_lookup_and_command_shape(self):
        makemsix = self.root / "makemsix"
        makemsix.touch()
        with patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}):
            builder = self.builder(platform="linux")
            self.assertEqual(builder.msix_packer(), makemsix.resolve())
            command = builder.msix_pack_command(builder.msix_packer(), self.root / "src", self.root / "out.msix")
            self.assertEqual(command[1:5], ["pack", "-d", str(self.root / "src"), "-p"])
        makeappx = self.root / "makeappx.exe"
        makeappx.touch()
        with patch.dict(os.environ, {"MAKEAPPX": str(makeappx)}):
            builder = self.builder(platform="windows")
            command = builder.msix_pack_command(builder.msix_packer(), self.root / "src", self.root / "out.msix")
            self.assertEqual(command[1:5], ["pack", "/d", str(self.root / "src"), "/p"])

    def test_msix_preflight_requires_windows_or_an_existing_image(self):
        self.configure_msix()
        makemsix = self.root / "makemsix"
        makemsix.touch()
        image = self.root / "app-image"
        image.mkdir()
        (image / "Sample.exe").touch()
        with patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}):
            with self.assertRaisesRegex(ValueError, "MSIX"):
                self.builder(platform="linux").preflight("msix")
            self.builder(platform="linux").preflight("msix", app_image=image)

    def test_msix_packs_an_existing_application_image(self):
        self.configure_msix()
        image = self.root / "app-image"
        (image / "app").mkdir(parents=True)
        (image / "app/demo.jar").touch()
        (image / "Sample.exe").write_text("launcher")
        makemsix = self.root / "makemsix"
        makemsix.touch()
        builder = self.builder(platform="linux")
        staged = []

        def run(command, **kwargs):
            self.assertIn("makemsix", Path(command[0]).name)
            source = Path(command[command.index("-d") + 1])
            output = Path(command[command.index("-p") + 1])
            staged.append(source)
            manifest = (source / "AppxManifest.xml").read_text()
            self.assertIn('Executable="Sample.exe"', manifest)
            self.assertIn('Version="1.2.3.0"', manifest)
            self.assertEqual({p.name for p in (source / "Assets").iterdir()},
                             {"StoreLogo.png", "Square44x44Logo.png", "Square150x150Logo.png",
                              "Wide310x150Logo.png", "Square310x310Logo.png"})
            output.write_text("msix")
            return subprocess.CompletedProcess(command, 0)

        with patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}), patch.object(builder, "run", side_effect=run):
            output = builder.package("msix", app_image=image)
        self.assertEqual(output, self.root / "dist/Sample-1.2.3.0.msix")
        self.assertEqual(output.read_text(), "msix")
        self.assertFalse(builder.workspace("msix").exists())
        self.assertFalse(staged[0].exists())

    def refresh_base(self, *, java="25.0.5.1", modules=("javafx.controls", "javafx.graphics", "java.base"),
                     cfg=True):
        """Build a minimal Windows app image as the base for a payload refresh."""
        image = self.root / "base-image"
        shutil.rmtree(image, ignore_errors=True)
        (image / "runtime").mkdir(parents=True)
        (image / "runtime/release").write_text(
            f'JAVA_VERSION="{java}"\nMODULES="{" ".join(modules)}"\n', encoding="utf-8")
        (image / "Sample.exe").write_text("launcher", encoding="utf-8")
        (image / "app").mkdir()
        (image / "app/app.jar").write_bytes(b"old main")
        (image / "app/obsolete-1.0.jar").write_bytes(b"old dependency")
        if cfg:
            (image / "app/Sample.cfg").write_text(
                "[Application]\n"
                "app.classpath=$APPDIR\\app.jar\n"
                "app.mainclass=example.Main\n"
                "app.classpath=$APPDIR\\obsolete-1.0.jar\n"
                "\n"
                "[JavaOptions]\n"
                "java-options=-Djpackage.app-version=1.2.3000\n"
                "java-options=--add-modules=javafx.controls\n",
                encoding="utf-8")
        return image

    def local_java_release(self):
        (self.jdk / "release").write_text('JAVA_VERSION="25.0.5.1"\n', encoding="utf-8")

    def test_msix_refresh_replaces_the_payload_and_keeps_the_base_runtime(self):
        self.configure_msix()
        path = self.root / "packaging.toml"
        path.write_text(path.read_text() + '\n[build]\nmode = "classpath"\njar = "build/libs/sample.jar"\n'
                                             'dependencies = "build/dependencies/*.jar"\n', encoding="utf-8")
        self.local_java_release()
        self.jar()
        self.jar("build/dependencies/library.jar")
        self.jar("build/dependencies/javafx-controls-25.0.1-win.jar")
        image = self.refresh_base()
        makemsix = self.root / "makemsix"
        makemsix.touch()
        builder = self.builder(platform="linux")
        calls, staged = [], {}

        def run(command, **kwargs):
            calls.append(command)
            if "makemsix" in Path(command[0]).name:
                source = Path(command[command.index("-d") + 1])
                staged["names"] = {p.name for p in (source / "app").iterdir()}
                staged["cfg"] = (source / "app/Sample.cfg").read_text(encoding="utf-8")
                staged["release"] = (source / "runtime/release").read_text(encoding="utf-8")
                staged["exe"] = (source / "Sample.exe").read_text(encoding="utf-8")
                Path(command[command.index("-p") + 1]).write_text("msix")
            return subprocess.CompletedProcess(command, 0)

        with patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}), patch.object(builder, "run", side_effect=run):
            output = builder.package("msix", app_image=image, refresh_app=True)
        self.assertEqual(output, self.root / "dist/Sample-1.2.3.0.msix")
        self.assertTrue(any("gradlew" in " ".join(command) for command in calls))
        self.assertEqual(staged["names"], {"app.jar", "library.jar", "Sample.cfg"})
        self.assertEqual([line for line in staged["cfg"].splitlines() if line.startswith("app.classpath")],
                         ["app.classpath=$APPDIR\\app.jar", "app.classpath=$APPDIR\\library.jar"])
        self.assertIn("app.mainclass=example.Main", staged["cfg"])
        self.assertIn("java-options=-Djpackage.app-version=1.2.3", staged["cfg"])
        self.assertIn("java-options=--add-modules=javafx.controls", staged["cfg"])
        self.assertEqual(staged["release"], 'JAVA_VERSION="25.0.5.1"\nMODULES="javafx.controls javafx.graphics java.base"\n')
        self.assertEqual(staged["exe"], "launcher")
        self.assertFalse(builder.workspace("msix").exists())

    def test_msix_refresh_rejects_an_incompatible_base(self):
        self.configure_msix()
        self.local_java_release()
        makemsix = self.root / "makemsix"
        makemsix.touch()
        builder = self.builder(platform="linux")
        with patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}):
            image = self.refresh_base(java="21.0.4")
            with self.assertRaisesRegex(ValueError, "Java 21"):
                builder.package("msix", app_image=image, refresh_app=True)
            image = self.refresh_base(modules=("java.base", "javafx.graphics"))
            with self.assertRaisesRegex(ValueError, "javafx.controls"):
                builder.package("msix", app_image=image, refresh_app=True)
            image = self.refresh_base(cfg=False)
            with self.assertRaisesRegex(ValueError, "exactly one"):
                builder.package("msix", app_image=image, refresh_app=True)
            image = self.refresh_base()
            (image / "runtime/release").unlink()
            with self.assertRaisesRegex(ValueError, "runtime/release"):
                builder.package("msix", app_image=image, refresh_app=True)

    def test_msix_refresh_requires_an_existing_application_image(self):
        self.configure_msix()
        with self.assertRaisesRegex(ValueError, "--refresh-app requires --app-image"):
            self.builder(platform="linux").package("msix", refresh_app=True)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = main(["--project", str(self.root), "build", "msix", "--refresh-app"])
        self.assertEqual(result, 1)
        self.assertIn("--refresh-app requires --app-image", stderr.getvalue())

    def test_msix_refresh_dry_run_rebuilds_only_the_application_payload(self):
        self.configure_msix()
        self.local_java_release()
        makemsix = self.root / "makemsix"
        makemsix.touch()
        image = self.refresh_base()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}), \
                patch("subprocess.run", side_effect=AssertionError("must not run")):
            result = main(["--project", str(self.root), "build", "msix", "--app-image", str(image),
                           "--refresh-app", "--dry-run", "--platform", "linux"])
        self.assertEqual(result, 0)
        commands = json.loads(stdout.getvalue())
        self.assertIn("gradlew", " ".join(commands["gradle"]))
        self.assertNotIn("jlink", commands)
        self.assertNotIn("jpackage", commands)
        self.assertIn("makemsix", commands["msix"][0])

    def test_reusable_workflow_builds_and_releases_msix(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/package-javafx.yml").read_text()
        self.assertIn("kind: msix", workflow)
        self.assertIn("dist/*.msix", workflow)
        self.assertIn("artifacts/**/*.msix", workflow)

    def test_msix_dry_run_prints_manifest_and_packer_command(self):
        self.configure_msix()
        makemsix = self.root / "makemsix"
        makemsix.touch()
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), patch.dict(os.environ, {"MAKEMSIX": str(makemsix)}), \
                patch("subprocess.run", side_effect=AssertionError("must not run")):
            result = main(["--project", str(self.root), "build", "msix", "--dry-run", "--platform", "windows"])
        self.assertEqual(result, 0)
        commands = json.loads(stdout.getvalue())
        self.assertIn('Name="Example.Sample"', commands["manifest"])
        self.assertIn("makemsix", commands["msix"][0])
        self.assertIn("jpackage", commands["jpackage"][0])
        self.assertFalse((self.root / ".packaging").exists())


class WorkspaceMigrationTests(unittest.TestCase):
    @unittest.skipUnless((Path(__file__).resolve().parents[3] / "ftp-file-pusher").is_dir(), "Workspace integration only")
    def test_all_twelve_clients_resolve_the_same_implementation(self):
        library = Path(__file__).resolve().parents[1]
        workspace = library.parents[1]
        specification = importlib.util.spec_from_file_location("migration", library / "tools/migrate_workspace.py")
        migration = importlib.util.module_from_spec(specification); specification.loader.exec_module(migration)
        specs = migration.app_specs(workspace)
        self.assertEqual(len(specs), 12)
        for spec in specs:
            root = spec["root"]
            with self.subTest(project=root.name):
                config = load_config(root)
                self.assertNotEqual(config.name, "Plics SW" if "megalodonte-app" in root.name else "invalid")
                result = subprocess.run([sys.executable, str(root / "scripts/package.py"), "show"], capture_output=True, text=True, check=True)
                report = json.loads(result.stdout)
                self.assertEqual(Path(report["library"]).resolve(), (library / "src/megalodonte_packaging").resolve())
                self.assertNotIn("subprocess.run", (root / "scripts/create-msi.py").read_text())


import sys

if __name__ == "__main__":
    unittest.main()
