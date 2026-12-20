# LingoForge

[Español](README.md) · **English** · [Download](https://github.com/bkngraff/LingoForge/releases/latest)

LingoForge is a free, open-source **game localization tool for Windows**. Review and edit CSV translation catalogs, use local AI translation with Ollama, and export a copy without changing the original. It supports compatible Unreal Engine localization profiles; it does not work with every game.

## Getting started

1. Download **Source code (zip)** from the [release page](https://github.com/bkngraff/LingoForge/releases/latest) and extract it.
2. Install Python 3 with Tkinter, then run `ABRIR_LINGOFORGE.bat` for the graphical editor. For the command-line interface, run `INICIAR_TRADUCTOR.bat`.
3. Open a compatible CSV. Search for a string, compare it with the original, and check the placeholder warnings before saving.
4. Choose **Export copy** to write a UTF-8 CSV with BOM. Your source file is not changed.

Columns, in order: `archivo,ruta_json,namespace,key,original,localized_actual,traduccion`.

## Batch translation with Ollama

The editor works without Ollama. For local machine translation, install [Ollama](https://ollama.com/), configure a text model, and select it in LingoForge. You can resume interrupted translation runs. When a run finishes, LingoForge requests to unload the model if it loaded it on the default local server. It leaves preloaded, remote, or unconfirmed models alone.

Before starting a game, run `ollama ps` to check what is still in memory. If you are not using a listed model elsewhere, `ollama stop MODEL_NAME` unloads it without deleting it. See the [Ollama documentation](https://docs.ollama.com/faq).

Google Cloud Translation and DeepL are optional, may incur charges, and receive the submitted text if selected. Do not publish API keys or private catalogs.

## Compatibility and license

Use only files you are allowed to localize. An exported catalog does not prove an in-game translation will load. Encrypted or unsupported resources are out of scope. Some profiles require separate tools such as retoc and .NET 8. No game assets are distributed with LingoForge.

LingoForge's source code is available under the [MIT License](LICENSE). Third-party tools and game assets retain their own licenses and rights.
