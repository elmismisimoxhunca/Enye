/* LD_PRELOAD timing shim for the keystroke profiler (tests/perf).
 *
 * GtkTextLayout builds a paragraph's PangoLayout in create_display():
 *   pango_layout_set_text()  (paragraph text)
 *   pango_layout_set_attributes()
 *   pango_layout_get_extents()  <- itemize + shape + line-break happen here
 * GTK calls these through the PLT, so they can be interposed. We count
 * set_text calls and their lengths (= paragraphs laid out) and time
 * get_extents (= Pango shaping/wrapping cost).
 *
 * Build: gcc -O2 -shared -fPIC -o pangoshim.so pangoshim.c -ldl
 * Read from Python with ctypes.CDLL(None).enye_shim_*.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <string.h>
#include <time.h>
#include <pthread.h>

typedef void *gpointer;

static double now(void)
{
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec + t.tv_nsec * 1e-9;
}

#define RING 4096
static int lengths[RING];
static int n_lengths;

/* stats: 0 set_text calls, 1 set_text chars total, 2 get_extents calls,
 * 3 get_extents seconds, 4 get_extents max seconds, 5 long (>=200 bytes)
 * set_text calls, 6 get_extents seconds on long layouts,
 * 7 get_pixel_extents seconds, 8 get_pixel_extents calls */
static double stats[16];
/* Event log: code >= 0 is a paragraph layout (byte length), negative
 * codes are markers from the driver; t is the get_extents time (ms). */
#define EVR 8192
static int ev_code[EVR];
static float ev_ms[EVR];
static int n_ev;
static gpointer last_layout;
static int last_len;
static pthread_t main_thread;
static int have_main;

static int on_main(void)
{
  if (!have_main) {
    main_thread = pthread_self();
    have_main = 1;
  }
  return pthread_equal(main_thread, pthread_self());
}

void pango_layout_set_text(gpointer layout, const char *text, int length)
{
  static void (*real)(gpointer, const char *, int);
  if (!real)
    real = dlsym(RTLD_NEXT, "pango_layout_set_text");
  real(layout, text, length);
  if (!on_main())
    return;
  int len = length < 0 ? (text ? (int)strlen(text) : 0) : length;
  stats[0] += 1;
  stats[1] += len;
  if (len >= 200)
    stats[5] += 1;
  if (n_lengths < RING)
    lengths[n_lengths++] = len;
  last_layout = layout;
  last_len = len;
}

void pango_layout_get_extents(gpointer layout, gpointer ink, gpointer logical)
{
  static void (*real)(gpointer, gpointer, gpointer);
  if (!real)
    real = dlsym(RTLD_NEXT, "pango_layout_get_extents");
  double t0 = now();
  real(layout, ink, logical);
  double dt = now() - t0;
  if (!on_main())
    return;
  stats[2] += 1;
  stats[3] += dt;
  if (dt > stats[4])
    stats[4] = dt;
  if (layout == last_layout && last_len >= 200)
    stats[6] += dt;
  if (n_ev < EVR) {
    ev_code[n_ev] = layout == last_layout ? last_len : 999999;
    ev_ms[n_ev] = dt * 1e3; n_ev++;
  }
  last_layout = NULL;
}

void pango_layout_get_pixel_extents(gpointer layout, gpointer ink, gpointer logical)
{
  static void (*real)(gpointer, gpointer, gpointer);
  if (!real)
    real = dlsym(RTLD_NEXT, "pango_layout_get_pixel_extents");
  double t0 = now();
  real(layout, ink, logical);
  double dt = now() - t0;
  if (!on_main())
    return;
  stats[7] += dt;
  stats[8] += 1;
}

/* ---- API for the driver -------------------------------------------- */

void enye_shim_mark_main(void)
{
  main_thread = pthread_self();
  have_main = 1;
}

double enye_shim_stat(int i)
{
  return (i >= 0 && i < 16) ? stats[i] : -1;
}

int enye_shim_take_lengths(int *out, int max)
{
  int n = n_lengths < max ? n_lengths : max;
  memcpy(out, lengths, n * sizeof(int));
  n_lengths = 0;
  return n;
}

void enye_shim_event(int code)
{
  if (n_ev < EVR) { ev_code[n_ev] = code; ev_ms[n_ev] = 0; n_ev++; }
}

int enye_shim_take_events(int *codes, float *ms, int max)
{
  int n = n_ev < max ? n_ev : max;
  memcpy(codes, ev_code, n * sizeof(int));
  memcpy(ms, ev_ms, n * sizeof(float));
  n_ev = 0;
  return n;
}

void enye_shim_reset(void)
{
  memset(stats, 0, sizeof stats);
  n_lengths = 0;
}
