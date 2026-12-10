# Licences and acknowledgements

Audiobook Maker is distributed under the [MIT licence](LICENSE) from version
2.0.0. Sitinox maintains the project. Ahmed (autodots-AHassan) contributed
parallel track processing and native speech synthesis in [PR #20] and authorised
relicensing his contribution under MIT.

[Version 1.0.0] and [version 1.1.0] retain their GNU GPL version 3 or later terms.
Their tags contain the corresponding licence text. The 2.0.0 package uses
Python's standard library for the EPUB container and writes ID3 tags directly.
Earlier releases used EbookLib (AGPL-3.0) and Mutagen (GPL-2.0 or later).

| Python dependency | Licence |
| --- | --- |
| [Beautiful Soup] | MIT |
| [Soup Sieve] | MIT |
| [python-docx] | MIT |
| [markdown-it-py] | MIT |
| [mdurl] | MIT |
| [lxml] | BSD-3-Clause, with additional upstream notices for components included in its wheels |
| [typing-extensions] | PSF-2.0 |
| [PyObjC core and Cocoa bindings] | MIT |

Homebrew installs the Python dependencies with their original licence files.
Audiobook Maker calls [FFmpeg] and [Poppler] as separate programs supplied by
Homebrew, and uses Apple's macOS speech, sound and notification services. Those
components are distributed under their own terms.

On Linux, Audiobook Maker runs [Piper] (GPL-3.0-or-later) or [eSpeak NG]
(GPL-3.0-or-later) as separate programs for speech. With pipx, select the
Piper extra to install it. The Docker image includes Piper by default. Each
Piper voice has its own licence, listed with the voice. The web interface can
run behind [Caddy] (Apache-2.0).

[PR #20]: https://github.com/sitinox/audiobook-maker/pull/20
[Version 1.0.0]: https://github.com/sitinox/audiobook-maker/blob/v1.0.0/LICENSE
[Version 1.1.0]: https://github.com/sitinox/audiobook-maker/blob/v1.1.0/LICENSE
[Beautiful Soup]: https://pypi.org/project/beautifulsoup4/
[Soup Sieve]: https://github.com/facelessuser/soupsieve
[python-docx]: https://github.com/python-openxml/python-docx
[lxml]: https://github.com/lxml/lxml
[markdown-it-py]: https://github.com/executablebooks/markdown-it-py
[mdurl]: https://github.com/executablebooks/mdurl
[typing-extensions]: https://github.com/python/typing_extensions
[PyObjC core and Cocoa bindings]: https://github.com/ronaldoussoren/pyobjc
[FFmpeg]: https://ffmpeg.org/legal.html
[Poppler]: https://poppler.freedesktop.org/
[Piper]: https://github.com/OHF-Voice/piper1-gpl
[eSpeak NG]: https://github.com/espeak-ng/espeak-ng
[Caddy]: https://caddyserver.com/
