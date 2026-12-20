# LingoForge

**Español** · [English](README.en.md) · [Descargar](https://github.com/bkngraff/LingoForge/releases/latest)

LingoForge es una aplicación gratuita de escritorio para preparar, revisar y exportar traducciones de juegos en Windows. Trabaja con catálogos CSV compatibles y con perfiles de localización admitidos. El original se conserva: el editor exporta una copia revisada.

## Empezar

1. Descargá el código o descomprimí el ZIP completamente.
2. Usá Python 3 con Tkinter. La versión de lanzamiento se prueba con Python 3.14 en Windows.
3. Abrí `ABRIR_LINGOFORGE.bat` y seleccioná un catálogo compatible. Para la interfaz por consola, usá `INICIAR_TRADUCTOR.bat`.
4. Para traducir localmente, instalá [Ollama](https://ollama.com/) y elegí un modelo de texto disponible. El editor CSV funciona sin un modelo. Google Cloud Translation y DeepL son opcionales, requieren tu propia configuración y pueden tener costo.

## Flujo recomendado

- Abrí un CSV compatible y usá el buscador o los filtros para localizar una frase.
- Revisá el original, editá la traducción y atendé las advertencias de variables.
- Elegí **Exportar copia** para guardar el resultado. La exportación usa UTF-8 con BOM.
- La opción de traducción por lotes admite reanudación. Para configurarla, revisá `config.json`.

El CSV usa estas columnas, en el mismo orden: `archivo,ruta_json,namespace,key,original,localized_actual,traduccion`.

## Compatibilidad y datos

La compatibilidad depende del perfil, formato y versión. Exportar un catálogo no demuestra que un juego cargue la traducción. Usá solo recursos que tengas permitido localizar. Los datos cifrados o de protección desconocida quedan fuera del alcance. No se incluyen recursos ni catálogos extraídos de juegos, binarios de terceros, pruebas realizadas en instalaciones reales ni archivos de usuario.

Algunos perfiles requieren una instalación compatible de [retoc](https://github.com/trumank/retoc) y .NET 8; si corresponde, la app te pedirá ubicarlos. El puente se distribuye como código y usa [UAssetAPI](https://github.com/atenfyr/UAssetAPI) como dependencia. Cada herramienta externa mantiene su licencia. No incluyas claves privadas en archivos que vayas a compartir. El proveedor local envía el texto al Ollama configurado; si elegís un servicio en la nube, los textos solicitados se envían a ese proveedor.

## Pruebas

Desde la carpeta del proyecto, ejecutá `EJECUTAR_PRUEBAS.bat`, o `py -3 -m unittest discover -v`. Las pruebas incluidas usan datos sintéticos; no necesitan copiar la instalación de ningún juego.

## Licencia

Código de LingoForge bajo la licencia [MIT](LICENSE). Está permitido usarlo, estudiarlo, modificarlo y redistribuirlo con el aviso de licencia. Las dependencias, juegos y sus recursos conservan sus propios derechos. LingoForge no está afiliado a los desarrolladores de los juegos ni a los proveedores externos.


## Ollama: liberar memoria después de traducir

No hace falta cerrar Ollama. LingoForge mantiene el modelo en memoria mientras procesa el lote y solicita su descarga al terminar o fallar si el modelo se cargó desde esta sesión y usa el servidor local predeterminado. Si el modelo ya estaba cargado, el servidor es remoto o el estado no se pudo confirmar, lo deja intacto.

Antes de abrir un juego, podés verificarlo con `ollama ps`. Si el modelo sigue cargado y no lo necesitás en otra aplicación, ejecutá `ollama stop NOMBRE_DEL_MODELO`. Eso no borra el modelo ni desinstala Ollama. [Documentación de Ollama](https://docs.ollama.com/faq).
