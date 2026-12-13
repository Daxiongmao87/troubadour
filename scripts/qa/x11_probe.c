/* #129: only run via xvfb-run on a private test display.
 * Capture our own window, click its marker and verify a changed pixel.
 * No daemon, network client or image files. */
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/XShm.h>
#include <sys/ipc.h>
#include <sys/shm.h>
#include <unistd.h>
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
    require(geteuid() != 0, "use an ordinary user account");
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

    XShmSegmentInfo segment = {0};
    require(XShmQueryExtension(d), "MIT-SHM unavailable");
    XImage *shared = XShmCreateImage(d, DefaultVisual(d, s), DefaultDepth(d, s),
                                     ZPixmap, NULL, &segment, width, height);
    require(shared != NULL, "create shared image");
    segment.shmid = shmget(IPC_PRIVATE, (size_t)shared->bytes_per_line * height,
                           IPC_CREAT | 0600);
    require(segment.shmid >= 0, "allocate private buffer");
    shared->data = segment.shmaddr = shmat(segment.shmid, NULL, 0);
    // Linux allows the server to attach after IPC_RMID. Mark the buffer for
    // removal before the next assertion so failures cannot leave it behind.
    require(shmctl(segment.shmid, IPC_RMID, NULL) == 0, "mark buffer for removal");
    require(segment.shmaddr != (void *)-1, "map private buffer");
    segment.readOnly = False;
    require(XShmAttach(d, &segment), "attach private buffer");
    XSync(d, False);
    double start = now_ms();
    XImage *image = XGetImage(d, w, 0, 0, width, height, AllPlanes, ZPixmap);
    double captured = now_ms();
    require(image != NULL, "capture");
    require(XShmGetImage(d, w, shared, 0, 0, AllPlanes), "shared capture");
    double copied = now_ms();
    int px = -1, py = -1;
    for (int j = 0; j < height; ++j)
        for (int i = 0; i < width; ++i)
            if (XGetPixel(shared, i, j) == white) {
                px = i;
                py = j;
            }
    require(px == x && py == y && XGetPixel(image, px, py) == white, "find marker");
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
    require(XShmGetImage(d, w, shared, 0, 0, AllPlanes)
            && XGetPixel(shared, px, py) == black, "shared marker cleared");
    require(XShmDetach(d, &segment), "detach shared buffer");
    XSync(d, False);
    XDestroyImage(shared);
    require(shmdt(segment.shmaddr) == 0, "unmap private buffer");
    struct shmid_ds info;
    require(shmctl(segment.shmid, IPC_STAT, &info) == -1, "buffer released");
    printf("PASS MIT-SHM capture=%.3fms buffer released\n", copied - captured);
    printf("PASS XTEST %d.%d window=(%d,%d) root=(%d,%d) raw=%d capture=%.3fms action=%.3fms\n",
           major, minor, px, py, rx, ry, bytes, captured - start, clicked - action);
    XDestroyImage(image);
    XFreeGC(d, gc);
    XDestroyWindow(d, w);
    XCloseDisplay(d);
    return 0;
}
