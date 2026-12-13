/* #129: only run via xvfb-run on a private test display.
 * Capture our own window, click its marker and verify a changed pixel.
 * No daemon, network client or image files. */
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static void require(int ok, const char *name) {
    if (!ok) {
        fprintf(stderr, "FAIL %s\n", name);
        exit(EXIT_FAILURE);
    }
}

static double now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec / 1000000.0;
}

int main(void) {
    const char *display = getenv("TROUBADOUR_TEST_XVFB");
    require(display && *display == ':', "use a dedicated xvfb-run display");
    Display *d = XOpenDisplay(display);
    require(d != NULL, "open private display");
    int event, error, major, minor;
    require(XTestQueryExtension(d, &event, &error, &major, &minor), "XTEST");
    int s = DefaultScreen(d);
    unsigned long black = BlackPixel(d, s), white = WhitePixel(d, s);
    enum { width = 320, height = 180, left = 41, top = 33, x = 219, y = 93 };
    Window w = XCreateSimpleWindow(d, RootWindow(d, s), left, top, width, height, 0, black, black);
    XSelectInput(d, w, ButtonPressMask | ButtonReleaseMask);
    XMapRaised(d, w);
    GC gc = XCreateGC(d, w, 0, NULL);
    XSetForeground(d, gc, white);
    XFillRectangle(d, w, gc, x, y, 1, 1);
    XSync(d, False);

    double start = now_ms();
    XImage *image = XGetImage(d, w, 0, 0, width, height, AllPlanes, ZPixmap);
    double captured = now_ms();
    require(image != NULL, "capture");
    int px = -1, py = -1;
    for (int j = 0; j < height; ++j)
        for (int i = 0; i < width; ++i)
            if (XGetPixel(image, i, j) == white) {
                px = i;
                py = j;
            }
    require(px == x && py == y, "find marker");
    int bytes = image->bytes_per_line * height;
    XDestroyImage(image);

    int rx, ry;
    Window child;
    require(XTranslateCoordinates(d, w, RootWindow(d, s), px, py, &rx, &ry, &child),
            "translate to root");
    require(rx == left + x && ry == top + y, "root offset");
    double action = now_ms();
    require(XTestFakeMotionEvent(d, s, rx, ry, CurrentTime), "move");
    XSync(d, False);
    Window root, under;
    int a, b, c, e;
    unsigned int mask;
    require(XQueryPointer(d, RootWindow(d, s), &root, &under, &a, &b, &c, &e, &mask)
            && under == w && a == rx && b == ry, "pointer over probe window");
    int pressed = XTestFakeButtonEvent(d, Button1, True, CurrentTime);
    int released = XTestFakeButtonEvent(d, Button1, False, CurrentTime);
    XSync(d, False);
    require(pressed && released, "click");
    XEvent ev;
    require(XCheckTypedWindowEvent(d, w, ButtonPress, &ev)
            && ev.xbutton.x == px && ev.xbutton.y == py, "button down at marker");
    require(XCheckTypedWindowEvent(d, w, ButtonRelease, &ev)
            && ev.xbutton.x == px && ev.xbutton.y == py, "button up at marker");
    double clicked = now_ms();
    XClearWindow(d, w);
    image = XGetImage(d, w, 0, 0, width, height, AllPlanes, ZPixmap);
    require(image && XGetPixel(image, px, py) == black, "marker cleared");
    printf("PASS XTEST %d.%d window=(%d,%d) root=(%d,%d) raw=%d capture=%.3fms action=%.3fms\n",
           major, minor, px, py, rx, ry, bytes, captured - start, clicked - action);
    XDestroyImage(image);
    XFreeGC(d, gc);
    XDestroyWindow(d, w);
    XCloseDisplay(d);
    return 0;
}
