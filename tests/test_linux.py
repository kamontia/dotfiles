"""実際の chezmoi で OS ごとの生成・適用を検証する。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
FAKES = SOURCE / "tests" / "fakes"
BASELINE = "33619f637684544c555e0b87847cf56ddc082148"
CHEZMOI = os.environ.get("CHEZMOI_TEST_BIN") or shutil.which("chezmoi") or "chezmoi"


class LinuxDotfilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.destination = self.root / "home"
        self.destination.mkdir()

    def command(self, *arguments: str, platform: str = "linux",
                input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        data = {"chezmoi": {"os": platform, "homeDir": str(self.destination)}}
        return subprocess.run(
            [CHEZMOI, "--config", os.devnull, "--config-format", "toml",
             "--source", str(SOURCE), "--destination", str(self.destination),
             "--cache", str(self.root / "cache"),
             "--persistent-state", str(self.root / "state.boltdb"),
             "--override-data", json.dumps(data), *arguments],
            input=input_text, text=True, capture_output=True, check=False,
            env={**os.environ, "PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=45,
        )

    def render(self, name: str, platform: str = "linux") -> str:
        original = SOURCE / name
        path = original.with_name(original.name + ".tmpl")
        if not path.exists():
            path = original
        result = self.command("execute-template", platform=platform,
                              input_text=path.read_text())
        self.assertEqual(result.returncode, 0, "テンプレートの生成に失敗")
        return result.stdout

    def baseline(self, name: str) -> str:
        return subprocess.run(
            ["git", "-C", str(SOURCE), "show", f"{BASELINE}:{name}"],
            text=True, capture_output=True, check=True,
        ).stdout

    def assert_mac_unchanged(self, name: str) -> None:
        self.assertTrue(self.render(name, "darwin") == self.baseline(name),
                        "Mac の既存出力が変わっています（内容は非表示）")

    def apply_files(self) -> None:
        result = self.command("apply", "--force", "--exclude", "scripts")
        self.assertEqual(result.returncode, 0, "隔離ディレクトリへの適用に失敗")

    def mac_git(self, *arguments: str, path: str = "/usr/bin:/bin",
                input_text: str | None = None) -> subprocess.CompletedProcess[str]:
        """Mac 用に生成した設定だけを読ませて、実際の git を動かす。"""
        config = self.root / "mac-gitconfig"
        config.write_text(self.render("executable_dot_gitconfig", "darwin"))
        shutil.copy(SOURCE / "dot_gitignore_global", self.destination / ".gitignore_global")
        return subprocess.run(
            ["git", *arguments], input=input_text, text=True, capture_output=True,
            check=False, cwd=self.root, timeout=15,
            env={"HOME": str(self.destination), "PATH": path, "LC_ALL": "C",
                 "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_TERMINAL_PROMPT": "0"},
        )

    def test_linuxでMac通知の実行予定がない(self) -> None:
        # Arrange
        # Act
        result = self.command("status")
        # Assert
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("configure-chezmoi-fetch-notify.sh", result.stdout)

    def test_linuxにLaunchAgentを配布しない(self) -> None:
        # Arrange
        # Act
        self.apply_files()
        # Assert
        self.assertFalse((self.destination / "Library").exists())

    def test_linuxにMac専用セットアップを配布しない(self) -> None:
        # Arrange
        # Act
        self.apply_files()
        # Assert
        self.assertFalse((self.destination / "setup.sh").exists())

    def test_linuxのapply後にverifyが成功する(self) -> None:
        # Arrange
        self.apply_files()
        # Act
        result = self.command("verify", "--exclude", "scripts")
        # Assert
        self.assertEqual(result.returncode, 0, "適用後の状態が一致していません")

    def test_適用済みファイルが書き換わるとverifyが失敗する(self) -> None:
        # Arrange
        self.apply_files()
        (self.destination / ".tmux.conf").write_text("# local drift\n")
        # Act
        result = self.command("verify", "--exclude", "scripts")
        # Assert
        self.assertNotEqual(result.returncode, 0)

    def test_linuxのbashログイン設定は既存profileを読み込む(self) -> None:
        # Arrange
        # Act
        value = self.render("dot_bash_profile")
        # Assert
        self.assertIn('. "$HOME/.profile"', value)

    def test_linuxのbash設定にMacの絶対パスがない(self) -> None:
        # Arrange
        # Act
        value = self.render("dot_bash_profile")
        # Assert
        self.assertNotIn("/Users/", value)

    def test_linuxのzprofileにHomebrewの起動がない(self) -> None:
        # Arrange
        # Act
        value = self.render("dot_zprofile")
        # Assert
        self.assertNotIn("/opt/homebrew", value)

    def test_linuxのzsh設定でColimaビルダーを指定しない(self) -> None:
        # Arrange
        # Act
        value = self.render("dot_zshrc")
        # Assert
        self.assertNotIn("BUILDX_BUILDER", value)

    def test_linuxのzsh設定はツール未導入でも構文が成立する(self) -> None:
        # Arrange
        value = self.render("dot_zshrc")
        zsh = shutil.which("zsh")
        if zsh is None:
            self.skipTest("zsh は未導入（追加インストールしない）")
        # Act
        result = subprocess.run([zsh, "-n"], input=value, text=True,
                                capture_output=True, check=False)
        # Assert
        self.assertEqual(result.returncode, 0, "zsh 設定の構文が無効です")

    def test_fzf本体未導入でもLinuxのzsh起動にエラーがない(self) -> None:
        # Arrange
        zsh = shutil.which("zsh")
        if zsh is None:
            self.skipTest("zsh は未導入（追加インストールしない）")
        (self.destination / ".fzf.zsh").write_text(
            'source "$CHEZMOI_TEST_HOME/.fzf/shell/key-bindings.zsh"\n')
        # Path references are injected into the isolated fixture without changing HOME.
        value = self.render("dot_zshrc").replace("$HOME", "$CHEZMOI_TEST_HOME")
        # Act
        result = subprocess.run(
            [zsh, "-df"], input=value, text=True, capture_output=True, check=False,
            env={**os.environ, "PATH": "/usr/bin:/bin",
                 "CHEZMOI_TEST_HOME": str(self.destination)}, timeout=15,
        )
        # Assert
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")

    def test_linuxのgit設定にMac認証ヘルパーがない(self) -> None:
        # Arrange
        # Act
        value = self.render("executable_dot_gitconfig")
        # Assert
        self.assertTrue("/Users/" not in value and "/opt/homebrew" not in value,
                        "Mac の絶対パスが残っています（内容は非表示）")

    def test_delta未導入のLinuxではGitページャーを設定しない(self) -> None:
        # Arrange
        # Act
        value = self.render("executable_dot_gitconfig")
        # Assert
        self.assertTrue("pager = delta" not in value, "未導入の delta が指定されています（内容は非表示）")

    def test_linuxのfish設定にMacの絶対パスがない(self) -> None:
        # Arrange
        # Act
        value = self.render("dot_config/private_fish/config.fish")
        # Assert
        self.assertNotIn("/Users/", value)

    def test_meld未導入のLinuxではGit差分ツールを指定しない(self) -> None:
        # Arrange
        config = self.root / "gitconfig"
        config.write_text(self.render("executable_dot_gitconfig"))
        # Act
        result = subprocess.run(["git", "config", "--file", str(config), "--get",
                                 "diff.tool"], capture_output=True, check=False)
        # Assert
        self.assertNotEqual(result.returncode, 0)

    def test_nvim未導入のLinuxではGitマージツールを指定しない(self) -> None:
        # Arrange
        config = self.root / "gitconfig"
        config.write_text(self.render("executable_dot_gitconfig"))
        # Act
        result = subprocess.run(["git", "config", "--file", str(config), "--get",
                                 "merge.tool"], capture_output=True, check=False)
        # Assert
        self.assertNotEqual(result.returncode, 0)

    def test_Macのbash設定が従来と一致する(self) -> None:
        self.assert_mac_unchanged("dot_bash_profile")

    def test_Macのzprofileが従来と一致する(self) -> None:
        self.assert_mac_unchanged("dot_zprofile")

    def test_Macのzsh設定はBedrock用の関数を除いて従来と一致する(self) -> None:
        # Arrange
        expected = re.sub(r"### Claude Code: bedrock by default.*?\n}\n\n", "",
                          self.baseline("dot_zshrc"), count=1, flags=re.DOTALL)
        # Act
        value = self.render("dot_zshrc", "darwin")
        # Assert
        self.assertTrue(value == expected, "Mac の zsh 設定が想定と違います（内容は非表示）")

    def test_公開するファイルにAWSのアカウント番号を含むARNがない(self) -> None:
        # Arrange
        account_arn = "arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}:"
        # Act
        result = subprocess.run(
            ["git", "-C", str(SOURCE), "grep", "--files-with-matches", "-I", "-E", account_arn],
            text=True, capture_output=True, check=False)
        # Assert
        self.assertEqual((result.returncode, result.stdout), (1, ""),
                         "アカウント番号を含む ARN が見つかりました（値は非表示）")

    def test_Macのgit設定は以前のユーザー名の場所を除いて従来と一致する(self) -> None:
        # Arrange
        old_gh = ("/Users/kamohara/.local/share/mise/installs/gh/2.86.0/"
                  "gh_2.86.0_macOS_arm64/bin/gh")
        expected = (self.baseline("executable_dot_gitconfig")
                    .replace("/Users/kamohara/.gitignore_global", "~/.gitignore_global")
                    .replace(old_gh, "gh"))
        # Act
        value = self.render("executable_dot_gitconfig", "darwin")
        # Assert
        self.assertTrue(value == expected, "Mac の git 設定が想定と違います（内容は非表示）")

    def test_Macのgitは配布した除外ファイルを使う(self) -> None:
        # Arrange
        repository = str(self.root / "repository")
        self.mac_git("init", "--quiet", repository)
        # Act
        result = self.mac_git("-C", repository, "check-ignore", "--quiet",
                              ".claude/settings.local.json")
        # Assert
        self.assertEqual(result.returncode, 0, "除外ファイルが読み込まれていません")

    def test_MacのgitはPATHにあるghでGitHubに認証する(self) -> None:
        # Arrange
        request = "protocol=https\nhost=github.com\n\n"
        # Act
        result = self.mac_git("credential", "fill", input_text=request,
                              path=f"{FAKES}:/usr/bin:/bin")
        # Assert
        self.assertIn("password=fake-token", result.stdout)

    def test_MacのgitはPATHにあるghでGistに認証する(self) -> None:
        # Arrange
        request = "protocol=https\nhost=gist.github.com\n\n"
        # Act
        result = self.mac_git("credential", "fill", input_text=request,
                              path=f"{FAKES}:/usr/bin:/bin")
        # Assert
        self.assertIn("password=fake-token", result.stdout)

    def test_gh未導入のMacのgitは認証に失敗して止まる(self) -> None:
        # Arrange
        request = "protocol=https\nhost=github.com\n\n"
        # Act
        result = self.mac_git("credential", "fill", input_text=request)
        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("password=", result.stdout)

    def test_Macのfish設定が従来と一致する(self) -> None:
        self.assert_mac_unchanged("dot_config/private_fish/config.fish")


if __name__ == "__main__":
    unittest.main()
