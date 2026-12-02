class SeuReserve < Formula
  desc "SEU lecture reservation console (seu-reserve)"
  homepage "https://github.com/muzijin701/seu-lecture-reserve-http"
  version "0.1.0"
  license "MIT"

  on_macos do
    on_arm do
      url "https://github.com/muzijin701/seu-lecture-reserve-http/releases/download/v0.1.0/seu-reserve-0.1.0-macos-arm64.tar.gz"
      sha256 "7b330612f159a23d7231b9b9127c4a3f8cffd770a5991997c72928df3ac0b680b"
    end
  end

  on_linux do
    on_intel do
      url "https://github.com/muzijin701/seu-lecture-reserve-http/releases/download/v0.1.0/seu-reserve-0.1.0-linux-x86_64.tar.gz"
      sha256 "3b4892fb080b62abe63a9b9127c4a3f8cffd770a5991997c72928df3ac0b68fe"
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
