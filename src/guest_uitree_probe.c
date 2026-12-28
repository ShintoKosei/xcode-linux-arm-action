/* SPDX-License-Identifier: GPL-3.0-only */
/*
 * Zero-Xcode In-Process Guest UI & Accessibility Tree Exporter Dylib
 * Cross-compiled on ARM64/x86_64 Linux via `clang --target=arm64-apple-* -nostdinc`
 * + `ld64.lld -dylib` against minimal TAPI `.tbd` stubs (`libSystem.B`, `libobjc.A`).
 *
 * Injected via `LC_LOAD_WEAK_DYLIB` (`@executable_path/idroid-uitree-probe.dylib`)
 * into staged `.app` / `.ipa` / `.tipa` bundles during `boot-and-test` so semantic
 * `wait-text`, `tap-text`, `assert-text`, and `dump-ui` commands work zero-code-change.
 */

typedef unsigned long size_t;
typedef long ssize_t;
typedef unsigned int uint32_t;
typedef int int32_t;
typedef signed char BOOL;
typedef double CGFloat;

#define YES ((BOOL)1)
#define NO  ((BOOL)0)
#define NULL ((void *)0)

typedef struct objc_class *Class;
typedef struct objc_object *id;
typedef struct objc_selector *SEL;
typedef id (*IMP)(id, SEL, ...);

typedef struct {
    CGFloat x;
    CGFloat y;
} CGPoint;

typedef struct {
    CGFloat width;
    CGFloat height;
} CGSize;

typedef struct {
    CGPoint origin;
    CGSize size;
} CGRect;

typedef void *pthread_t;
typedef struct __sFILE FILE;

/* libSystem.B imports */
extern FILE *fopen(const char *path, const char *mode);
extern int fclose(FILE *fp);
extern size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *fp);
extern int fputc(int c, FILE *fp);
extern int rename(const char *oldpath, const char *newpath);
extern int mkdir(const char *path, int mode);
extern char *getenv(const char *name);
extern int snprintf(char *str, size_t size, const char *format, ...);
extern size_t strlen(const char *s);
extern unsigned int sleep(unsigned int seconds);
extern int usleep(unsigned int usec);
extern int pthread_create(pthread_t *thread, const void *attr, void *(*start_routine)(void *), void *arg);
extern int pthread_detach(pthread_t thread);

/* libobjc.A imports */
extern Class objc_getClass(const char *name);
extern SEL sel_registerName(const char *str);
extern void objc_msgSend(void);
extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *pool);
extern Class objc_allocateClassPair(Class superclass, const char *name, size_t extraBytes);
extern BOOL class_addMethod(Class cls, SEL name, IMP imp, const char *types);
extern void objc_registerClassPair(Class cls);

static id msg_id_0(id recv, const char *sel) {
    if (!recv) return NULL;
    return ((id (*)(id, SEL))objc_msgSend)(recv, sel_registerName(sel));
}

static id msg_id_1(id recv, const char *sel, id a0) {
    if (!recv) return NULL;
    return ((id (*)(id, SEL, id))objc_msgSend)(recv, sel_registerName(sel), a0);
}

static id msg_id_idx(id recv, const char *sel, unsigned long idx) {
    if (!recv) return NULL;
    return ((id (*)(id, SEL, unsigned long))objc_msgSend)(recv, sel_registerName(sel), idx);
}

static unsigned long msg_ulong_0(id recv, const char *sel) {
    if (!recv) return 0;
    return ((unsigned long (*)(id, SEL))objc_msgSend)(recv, sel_registerName(sel));
}

static BOOL msg_bool_0(id recv, const char *sel) {
    if (!recv) return NO;
    return ((BOOL (*)(id, SEL))objc_msgSend)(recv, sel_registerName(sel));
}

static BOOL msg_responds(id recv, const char *sel) {
    if (!recv) return NO;
    return ((BOOL (*)(id, SEL, SEL))objc_msgSend)(
        recv, sel_registerName("respondsToSelector:"), sel_registerName(sel)
    );
}

static CGFloat msg_cgfloat_0(id recv, const char *sel) {
    if (!recv) return 1.0;
    return ((CGFloat (*)(id, SEL))objc_msgSend)(recv, sel_registerName(sel));
}

static CGRect msg_rect_0(id recv, const char *sel) {
    CGRect zero = {{0.0, 0.0}, {0.0, 0.0}};
    if (!recv) return zero;
    return ((CGRect (*)(id, SEL))objc_msgSend)(recv, sel_registerName(sel));
}

static CGRect msg_convert_rect(id view, CGRect r, id target) {
    if (!view) return r;
    return ((CGRect (*)(id, SEL, CGRect, id))objc_msgSend)(
        view, sel_registerName("convertRect:toView:"), r, target
    );
}

static const char *nsstring_utf8(id nsstr) {
    if (!nsstr) return NULL;
    if (!msg_responds(nsstr, "UTF8String")) return NULL;
    return ((const char *(*)(id, SEL))objc_msgSend)(nsstr, sel_registerName("UTF8String"));
}

static const char *class_name_utf8(id obj) {
    if (!obj) return "View";
    id cls_str = NULL;
    Class fn_cls = objc_getClass("NSString");
    if (fn_cls && msg_responds(obj, "class")) {
        id desc = msg_id_0(msg_id_0(obj, "class"), "description");
        const char *s = nsstring_utf8(desc);
        if (s && s[0]) return s;
    }
    (void)cls_str;
    return "UIView";
}

static void write_cstr(FILE *fp, const char *s) {
    if (s && s[0]) {
        fwrite(s, 1, strlen(s), fp);
    }
}

static void write_json_escaped(FILE *fp, const char *s) {
    fputc('"', fp);
    if (s) {
        for (size_t i = 0; s[i] != '\0'; i++) {
            unsigned char c = (unsigned char)s[i];
            if (c == '"') {
                write_cstr(fp, "\\\"");
            } else if (c == '\\') {
                write_cstr(fp, "\\\\");
            } else if (c == '\n') {
                write_cstr(fp, "\\n");
            } else if (c == '\r') {
                write_cstr(fp, "\\r");
            } else if (c == '\t') {
                write_cstr(fp, "\\t");
            } else if (c >= 0x20) {
                fputc((int)c, fp);
            }
        }
    }
    fputc('"', fp);
}

static void dump_view_node(FILE *fp, id view, int depth, int *total_nodes) {
    if (!view || depth > 24 || *total_nodes >= 512) {
        write_cstr(fp, "{}");
        return;
    }
    (*total_nodes)++;

    BOOL hidden = msg_responds(view, "isHidden") ? msg_bool_0(view, "isHidden") : NO;
    if (!hidden && msg_responds(view, "alpha")) {
        if (msg_cgfloat_0(view, "alpha") <= 0.01) {
            hidden = YES;
        }
    }

    CGRect bounds = msg_responds(view, "bounds") ? msg_rect_0(view, "bounds") : (CGRect){{0, 0}, {0, 0}};
    CGRect screen_r = msg_responds(view, "convertRect:toView:") ? msg_convert_rect(view, bounds, NULL) : bounds;

    const char *acc_label = msg_responds(view, "accessibilityLabel")
        ? nsstring_utf8(msg_id_0(view, "accessibilityLabel"))
        : NULL;
    const char *acc_id = msg_responds(view, "accessibilityIdentifier")
        ? nsstring_utf8(msg_id_0(view, "accessibilityIdentifier"))
        : NULL;
    const char *acc_val = msg_responds(view, "accessibilityValue")
        ? nsstring_utf8(msg_id_0(view, "accessibilityValue"))
        : NULL;
    const char *text_val = NULL;
    if (msg_responds(view, "text")) {
        text_val = nsstring_utf8(msg_id_0(view, "text"));
    }
    const char *title_val = NULL;
    if (msg_responds(view, "currentTitle")) {
        title_val = nsstring_utf8(msg_id_0(view, "currentTitle"));
    } else if (msg_responds(view, "title")) {
        title_val = nsstring_utf8(msg_id_0(view, "title"));
    }

    char frame_buf[160];
    snprintf(
        frame_buf,
        sizeof(frame_buf),
        "{\"x\":%.2f,\"y\":%.2f,\"width\":%.2f,\"height\":%.2f}",
        (double)screen_r.origin.x,
        (double)screen_r.origin.y,
        (double)screen_r.size.width,
        (double)screen_r.size.height
    );

    write_cstr(fp, "{\"class\":");
    write_json_escaped(fp, class_name_utf8(view));
    write_cstr(fp, ",\"hidden\":");
    write_cstr(fp, hidden ? "true" : "false");
    write_cstr(fp, ",\"frame\":");
    write_cstr(fp, frame_buf);
    if (acc_label && acc_label[0]) {
        write_cstr(fp, ",\"accessibilityLabel\":");
        write_json_escaped(fp, acc_label);
    }
    if (acc_id && acc_id[0]) {
        write_cstr(fp, ",\"accessibilityIdentifier\":");
        write_json_escaped(fp, acc_id);
    }
    if (acc_val && acc_val[0]) {
        write_cstr(fp, ",\"value\":");
        write_json_escaped(fp, acc_val);
    }
    if (text_val && text_val[0]) {
        write_cstr(fp, ",\"text\":");
        write_json_escaped(fp, text_val);
    }
    if (title_val && title_val[0]) {
        write_cstr(fp, ",\"title\":");
        write_json_escaped(fp, title_val);
    }

    write_cstr(fp, ",\"subviews\":[");
    if (!hidden && msg_responds(view, "subviews") && *total_nodes < 512) {
        id subviews = msg_id_0(view, "subviews");
        unsigned long count = msg_ulong_0(subviews, "count");
        for (unsigned long i = 0; i < count && *total_nodes < 512; i++) {
            if (i > 0) fputc(',', fp);
            id child = msg_id_idx(subviews, "objectAtIndex:", i);
            dump_view_node(fp, child, depth + 1, total_nodes);
        }
    }
    write_cstr(fp, "]}");
}

static id dump_main_thread_imp(id self_obj, SEL _cmd, id unused_arg) {
    (void)self_obj;
    (void)_cmd;
    (void)unused_arg;
    void *pool = objc_autoreleasePoolPush();

    Class app_cls = objc_getClass("UIApplication");
    if (!app_cls) {
        app_cls = objc_getClass("NSApplication");
    }
    if (!app_cls) {
        objc_autoreleasePoolPop(pool);
        return NULL;
    }
    id app = msg_id_0((id)app_cls, "sharedApplication");
    if (!app) {
        objc_autoreleasePoolPop(pool);
        return NULL;
    }

    const char *out_path = getenv("IDROID_UITREE_OUT");
    if (!out_path || !out_path[0]) {
        mkdir("/private/var/idroid", 0755);
        out_path = "/private/var/idroid/ui-tree.json";
    }
    char tmp_path[512];
    snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", out_path);

    FILE *fp = fopen(tmp_path, "wb");
    if (!fp) {
        objc_autoreleasePoolPop(pool);
        return NULL;
    }

    write_cstr(fp, "{\"version\":1,\"windows\":[");
    int total_nodes = 0;
    int emitted_win = 0;

    /* Prefer UIScene / UIWindowScene.windows on iOS 15+, falling back to [app windows] */
    if (msg_responds(app, "connectedScenes")) {
        id scenes_set = msg_id_0(app, "connectedScenes");
        id scenes_arr = msg_id_0(scenes_set, "allObjects");
        unsigned long sc_count = msg_ulong_0(scenes_arr, "count");
        for (unsigned long s = 0; s < sc_count && total_nodes < 512; s++) {
            id scene = msg_id_idx(scenes_arr, "objectAtIndex:", s);
            if (msg_responds(scene, "windows")) {
                id wins = msg_id_0(scene, "windows");
                unsigned long w_count = msg_ulong_0(wins, "count");
                for (unsigned long w = 0; w < w_count && total_nodes < 512; w++) {
                    id win = msg_id_idx(wins, "objectAtIndex:", w);
                    if (emitted_win > 0) fputc(',', fp);
                    dump_view_node(fp, win, 0, &total_nodes);
                    emitted_win++;
                }
            }
        }
    }
    if (emitted_win == 0 && msg_responds(app, "windows")) {
        id wins = msg_id_0(app, "windows");
        unsigned long w_count = msg_ulong_0(wins, "count");
        for (unsigned long w = 0; w < w_count && total_nodes < 512; w++) {
            id win = msg_id_idx(wins, "objectAtIndex:", w);
            if (emitted_win > 0) fputc(',', fp);
            dump_view_node(fp, win, 0, &total_nodes);
            emitted_win++;
        }
    }

    write_cstr(fp, "]}\n");
    fclose(fp);
    rename(tmp_path, out_path);

    objc_autoreleasePoolPop(pool);
    return NULL;
}

static void *idroid_uitree_poll_thread(void *arg) {
    (void)arg;
    sleep(1);

    Class nsobj = objc_getClass("NSObject");
    if (!nsobj) return NULL;
    Class helper_cls = objc_getClass("__IDroidUITreeDumper");
    if (!helper_cls) {
        helper_cls = objc_allocateClassPair(nsobj, "__IDroidUITreeDumper", 0);
        if (helper_cls) {
            class_addMethod(
                helper_cls,
                sel_registerName("idroidDump:"),
                (IMP)dump_main_thread_imp,
                "@@:@"
            );
            objc_registerClassPair(helper_cls);
        }
    }
    if (!helper_cls) return NULL;
    id helper = msg_id_0(msg_id_0((id)helper_cls, "alloc"), "init");
    if (!helper) return NULL;

    SEL dump_sel = sel_registerName("idroidDump:");
    SEL main_sel = sel_registerName("performSelectorOnMainThread:withObject:waitUntilDone:");
    for (;;) {
        ((void (*)(id, SEL, SEL, id, BOOL))objc_msgSend)(
            helper, main_sel, dump_sel, NULL, YES
        );
        usleep(450000);
    }
    return NULL;
}

__attribute__((constructor))
static void idroid_uitree_probe_init(void) {
    const char *disabled = getenv("IDROID_DISABLE_UITREE_PROBE");
    if (disabled && disabled[0] == '1') {
        return;
    }
    pthread_t tid = NULL;
    if (pthread_create(&tid, NULL, idroid_uitree_poll_thread, NULL) == 0 && tid) {
        pthread_detach(tid);
    }
}
