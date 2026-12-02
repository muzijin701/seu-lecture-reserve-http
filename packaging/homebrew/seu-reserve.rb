class SeuReserve < Formula
  desc "SEU lecture reservation console (seu-reserve)"
  homepage "https://github.com/MuZiJin701/seu-lecture-reserve-http"
  version "0.1.0"
  license "MIT"

  on_macos do
    on_arm do
      url "https://github.com/MuZiJin701/seu-lecture-reserve-http/releases/download/v0.1.0/seu-reserve-0.1.0-macos-arm64.tar.gz"
      sha256 "REPLACE_WITH_MACOS_ARM64_SHA256"
    end
  end

  on_linux do
    on_intel do
      url "https://github.com/MuZiJin701/seu-lecture-reserve-http/releases/download/v0.1.0/seu-reserve-0.1.0-linux-x86_64.tar.gz"
      sha256 "REPLACE_WITH_LINUX_X86_64_SHA256"
    end
  end

  def install
    # Keep Homebrew installs clean in ~/.seu-reserve rather than inside Cellar.
    rm_rf "data"
    libexec.install Dir["*"]
    bin.install_symlink libexec/"seu-reserve"
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/seu-reserve --version")
  end
end
