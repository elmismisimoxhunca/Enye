project(
  'enye',
  version: '0.1.0',
  meson_version: '>= 0.59.0'
)

# Enye is a fork of Apostrophe (https://gitlab.gnome.org/World/apostrophe).

fs = import('fs')
gnome  = import('gnome')
i18n   = import('i18n')
python = import('python')

py_installation = python.find_installation('python3')
if not py_installation.found()
    error('No valid python3 binary found')
endif
if not py_installation.language_version().version_compare('>=3.10')
  error('Enye requires Python >= 3.10')
endif

if get_option('profile') == 'development'
  profile = '.Devel'
  name_suffix = ' (Development)'
  vcs_tag = run_command('git', 'rev-parse', '--short', 'HEAD', check: false).stdout().strip()
  version_suffix = vcs_tag == '' ? '-devel' : '-@0@'.format(vcs_tag)
else
  profile = ''
  name_suffix = ''
  version_suffix = ''
endif

# Single source of truth for the application identity.
application_id = get_option('app_id') + profile
# GSettings path derived from the id: app.enye.Enye -> /app/enye/Enye/
schema_path = '/' + application_id.replace('.', '/') + '/'
# Internal GResource prefix. It does not need to follow the app id.
resource_prefix = '/app/enye/Enye'

# The GObject-introspection typelibs are what Enye really needs at runtime;
# pkg-config development files are optional (they are often not installed).
dependency('gtk4', version: '>= 4.12', required: false)
dependency('libadwaita-1', version: '>= 1.5', required: false)

find_program('glib-compile-schemas', required: true)
find_program('gtk-update-icon-cache', required: false)
find_program('update-desktop-database', required: false)

gettext_package = meson.project_name()
prefix = get_option('prefix')
localedir = prefix / get_option('localedir')
datadir = prefix / get_option('datadir')
pkgdatadir = datadir / meson.project_name()
# The Python package lives in a private directory so it can never clash with
# other Python packages and is removed together with the rest of Enye.
pythondir = pkgdatadir / 'python'
bindir = prefix / get_option('bindir')
podir = meson.project_source_root() / 'po'

subdir('data')
subdir('po')

install_subdir(
  'enye',
  install_dir: pythondir,
  exclude_directories: ['__pycache__'],
)

conf = configuration_data()
conf.set('DATA_DIR', datadir)
conf.set('PKGDATA_DIR', pkgdatadir)
conf.set('LOCALE_DIR', localedir)
conf.set('LOCALEDIR', localedir)
conf.set('PYTHON_DIR', pythondir)
conf.set('VERSION', meson.project_version() + version_suffix)
conf.set('LOCAL_BUILD', 'False')
conf.set('SCHEMAS_DIR', '')
conf.set('PROFILE', profile)
conf.set('NAME_SUFFIX', name_suffix)
conf.set('GETTEXT_PACKAGE', gettext_package)
conf.set('APP_ID', application_id)
conf.set('APP_NAME', get_option('app_name'))
conf.set('WEBSITE', get_option('website'))
conf.set('ISSUE_URL', get_option('issue_url'))
conf.set('RESOURCE_PREFIX', resource_prefix)

configure_file(
  input: 'enye.in',
  output: 'enye',
  configuration: conf,
  install_dir: get_option('bindir'),
  install_mode: 'rwxr-xr-x',
)

configure_file(
  input: 'config.py.in',
  output: 'config.py',
  configuration: conf,
  install_dir: pythondir / 'enye'
)

gnome.post_install(
  glib_compile_schemas: true,
  gtk_update_icon_cache: true,
  update_desktop_database: true,
)
