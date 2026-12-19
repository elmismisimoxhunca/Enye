# Desktop file
desktop_conf = configuration_data()
desktop_conf.set('icon', application_id)
desktop_conf.set('app-name', get_option('app_name'))
desktop_conf.set('bindir', bindir)
# Without MimeType, installing Enye never changes which application opens
# Markdown files (a desktop file in ~/.local/share/applications takes
# precedence over system ones when no default is configured).
desktop_conf.set('mime-type-line', get_option('register_mime_types')
  ? 'MimeType=text/markdown;text/x-markdown;text/plain;' : '')
desktop_file = i18n.merge_file(
  input: configure_file(
    input: 'enye.desktop.in.in',
    output: 'enye.desktop.in',
    configuration: desktop_conf
  ),
  output: '@0@.desktop'.format(application_id),
  po_dir: podir,
  type: 'desktop',
  install: true,
  install_dir: get_option('datadir') / 'applications'
)

desktop_file_validate = find_program('desktop-file-validate', required: false)
if desktop_file_validate.found()
  test('Validate desktop file', desktop_file_validate, args: desktop_file.full_path())
endif

# AppStream metainfo
appdata_conf = configuration_data()
appdata_conf.set('app-id', application_id)
appdata_conf.set('app-name', get_option('app_name'))
appdata_conf.set('gettext-package', gettext_package)
appdata_file = i18n.merge_file(
  input: configure_file(
    input: 'enye.metainfo.xml.in',
    output: 'enye.metainfo.xml.in',
    configuration: appdata_conf
  ),
  output: '@0@.metainfo.xml'.format(application_id),
  po_dir: podir,
  install: true,
  install_dir: get_option('datadir') / 'metainfo'
)

# GSettings schema
schema_conf = configuration_data()
schema_conf.set('app-id', application_id)
schema_conf.set('schema-path', schema_path)
schema_file = configure_file(
  input: 'enye.gschema.xml.in',
  output: '@0@.gschema.xml'.format(application_id),
  configuration: schema_conf,
  install: true,
  install_dir: get_option('datadir') / 'glib-2.0' / 'schemas'
)
# compiled copy in the build dir, for running uninstalled and for the tests
custom_target('gschemas.compiled',
  output: 'gschemas.compiled',
  input: schema_file,
  command: [find_program('glib-compile-schemas'), '--strict',
            '--targetdir=@OUTDIR@', meson.current_build_dir()],
  build_by_default: true,
)

# Resources
ui_config = configuration_data()
ui_config.set('app-id', application_id)
ui_config.set('app-name', get_option('app_name'))
ui_config.set('version', meson.project_version() + version_suffix)
ui_dependencies = []
foreach ui_file: files('ui/About.ui.in')
  ui_dependencies += configure_file(
    input:  ui_file,
    output: '@BASENAME@',
    configuration: ui_config
  )
endforeach

# D-Bus service file
service_conf = configuration_data()
service_conf.set('app-id', application_id)
service_conf.set('bindir', bindir)
configure_file(
  input: 'enye.service.in',
  output: '@0@.service'.format(application_id),
  install: true,
  install_dir: get_option('datadir') / 'dbus-1' / 'services',
  configuration: service_conf
)

subdir('icons')
subdir('styles')

install_subdir('lua', install_dir: pkgdatadir)
install_subdir('media',
  exclude_directories: ['css/gtk', 'icons'],
  exclude_files: ['enye_markdown.md'],
  install_dir: pkgdatadir)
install_subdir('pandoc_templates', install_dir: pkgdatadir)
install_subdir('reference_files', install_dir: pkgdatadir)

resources = gnome.compile_resources(
  meson.project_name(),
  meson.project_name() + '.gresource.xml',
  gresource_bundle: true,
  install: true,
  install_dir: pkgdatadir,
  dependencies: [ui_dependencies]
)
