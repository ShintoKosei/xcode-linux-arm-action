/* SPDX-License-Identifier: GPL-3.0-only */
/*
 * Zero-Xcode guest boot helper daemon (/usr/libexec/idroid-installd) compiled
 * natively on Linux ARM64 with -nostdinc against minimal libSystem.B / libobjc.A
 * TBD v4 stubs and registered via `fwprep job -root <root>`.
 *
 * Responsibilities inside the booted iOS/iPadOS/tvOS guest:
 *   1. Parse /private/var/idroid/boot-plan.env
 *   2. Wait for LSApplicationWorkspace & MCMAppBundleContainer (write home-ready)
 *   3. Install staged .app into MCM bundle/data containers, apply APP_GROUPS,
 *      and rebuild LaunchServices databases
 *   4. Start CoreLocation CLSimulationManager GPS simulation if requested
 *   5. Launch target BUNDLE_ID in foreground via LSApplicationWorkspace
 *   6. Atomically write /private/var/idroid/boot-ready and stay resident
 */

typedef unsigned long size_t;
typedef long ssize_t;
typedef unsigned int mode_t;
typedef unsigned int useconds_t;
typedef signed char BOOL;
typedef struct __sFILE FILE;
typedef void *id;
typedef void *Class;
typedef void *SEL;
typedef void *xpc_object_t;

#define NULL ((void *)0)
#define YES ((BOOL)1)
#define NO ((BOOL)0)
#define RTLD_NOW 0x2
#define RTLD_GLOBAL 0x8
#define RTLD_DEFAULT ((void *)-2)
#define F_OK 0
#define XPC_ARRAY_APPEND ((size_t)-1)

extern void *dlopen(const char *path, int mode);
extern void *dlsym(void *handle, const char *symbol);
extern Class objc_getClass(const char *name);
extern SEL sel_registerName(const char *str);
extern void objc_msgSend(void);
extern void *objc_autoreleasePoolPush(void);
extern void objc_autoreleasePoolPop(void *pool);

extern unsigned int sleep(unsigned int seconds);
extern int usleep(useconds_t usec);
extern FILE *fopen(const char *path, const char *mode);
extern char *fgets(char *buf, int size, FILE *stream);
extern size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *stream);
extern int fclose(FILE *stream);
extern int mkdir(const char *path, mode_t mode);
extern int rename(const char *oldpath, const char *newpath);
extern int unlink(const char *path);
extern int access(const char *path, int amode);
extern int chmod(const char *path, mode_t mode);
extern int *__error(void);
extern char *getenv(const char *name);
extern int strcmp(const char *a, const char *b);
extern int strncmp(const char *a, const char *b, size_t n);
extern size_t strlen(const char *s);
extern char *strchr(const char *s, int c);
extern double strtod(const char *nptr, char **endptr);
extern int snprintf(char *str, size_t size, const char *fmt, ...);

typedef id (*msg_id_fn)(id, SEL);
typedef id (*msg_id_cstr_fn)(id, SEL, const char *);
typedef id (*msg_id_id_fn_compat)(id, SEL, id);
typedef id (*msg_id_id_bool_ptr_ptr_fn)(id, SEL, id, BOOL, BOOL *, id *);
typedef BOOL (*msg_bool_sel_fn)(id, SEL, SEL);
typedef BOOL (*msg_bool_id_fn)(id, SEL, id);
typedef BOOL (*msg_bool_3bool_fn)(id, SEL, BOOL, BOOL, BOOL);
typedef void (*msg_void_fn)(id, SEL);
typedef void (*msg_void_bool_fn)(id, SEL, BOOL);
typedef void (*msg_void_id_fn)(id, SEL, id);
typedef void (*msg_void_long_fn)(id, SEL, long);
typedef id (*msg_id_2double_fn)(id, SEL, double, double);
typedef const char *(*msg_cstr_fn)(id, SEL);

typedef xpc_object_t (*xpc_dict_create_fn)(const char *const *, const xpc_object_t *, size_t);
typedef xpc_object_t (*xpc_array_create_fn)(const xpc_object_t *, size_t);
typedef void (*xpc_array_set_string_fn)(xpc_object_t, size_t, const char *);
typedef void (*xpc_dict_set_string_fn)(xpc_object_t, const char *, const char *);
typedef void (*xpc_dict_set_value_fn)(xpc_object_t, const char *, xpc_object_t);
typedef void (*xpc_release_fn)(xpc_object_t);
typedef id (*sbs_frontmost_fn)(void);
typedef void (*cf_release_fn)(id);
typedef unsigned long long (*cm_set_cs_info_fn)(const char *, xpc_object_t, xpc_object_t);

struct boot_plan {
    char bundle_id[512];
    char staged_app[1024];
    char app_name[512];
    char app_groups[2048];
    char gps_lat[128];
    char gps_lon[128];
    char clipboard_text[2048];
};

static struct boot_plan g_plan;
static char g_line[2560];
static char g_part_path[1024];
static char g_dst_app[1536];
static char g_old_app[1600];
static char g_app_id_val[640];
static char g_diag_buf[1024];
static char g_frontmost_buf[512];

static void copy_str(char *dst, size_t dst_size, const char *src) {
    if (!dst || dst_size == 0) {
        return;
    }
    if (!src) {
        dst[0] = '\0';
        return;
    }
    size_t i = 0;
    while (i + 1 < dst_size && src[i] != '\0') {
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
}

static void trim_crlf(char *line) {
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) {
        line[--len] = '\0';
    }
}

static void write_atomic_file(const char *target_path, const char *content) {
    snprintf(g_part_path, sizeof(g_part_path), "%s.part", target_path);
    FILE *fp = fopen(g_part_path, "wb");
    if (!fp) {
        return;
    }
    size_t len = strlen(content);
    if (len > 0) {
        fwrite(content, 1, len, fp);
    }
    fclose(fp);
    chmod(g_part_path, 0644);
    rename(g_part_path, target_path);
}

static void diag_init(void) {
    FILE *fp = fopen("/private/var/idroid/install-diag.log", "wb");
    if (fp) {
        fclose(fp);
        chmod("/private/var/idroid/install-diag.log", 0644);
    }
}

static void diag_log(const char *msg) {
    if (!msg) {
        return;
    }
    FILE *fp = fopen("/private/var/idroid/install-diag.log", "ab");
    if (!fp) {
        return;
    }
    size_t len = strlen(msg);
    if (len > 0) {
        fwrite(msg, 1, len, fp);
    }
    fwrite("\n", 1, 1, fp);
    fclose(fp);
    chmod("/private/var/idroid/install-diag.log", 0644);
}

static void load_boot_plan(struct boot_plan *plan) {
    plan->bundle_id[0] = '\0';
    plan->staged_app[0] = '\0';
    plan->app_name[0] = '\0';
    plan->app_groups[0] = '\0';
    plan->gps_lat[0] = '\0';
    plan->gps_lon[0] = '\0';
    plan->clipboard_text[0] = '\0';

    FILE *fp = fopen("/private/var/idroid/boot-plan.env", "rb");
    if (fp) {
        while (fgets(g_line, (int)sizeof(g_line), fp) != NULL) {
            trim_crlf(g_line);
            if (g_line[0] == '\0' || g_line[0] == '#') {
                continue;
            }
            char *eq = strchr(g_line, '=');
            if (!eq) {
                continue;
            }
            *eq = '\0';
            const char *key = g_line;
            const char *val = eq + 1;
            if (strcmp(key, "BUNDLE_ID") == 0) {
                copy_str(plan->bundle_id, sizeof(plan->bundle_id), val);
            } else if (strcmp(key, "STAGED_APP") == 0) {
                copy_str(plan->staged_app, sizeof(plan->staged_app), val);
            } else if (strcmp(key, "APP_NAME") == 0) {
                copy_str(plan->app_name, sizeof(plan->app_name), val);
            } else if (strcmp(key, "APP_GROUPS") == 0) {
                copy_str(plan->app_groups, sizeof(plan->app_groups), val);
            } else if (strcmp(key, "GPS_LAT") == 0) {
                copy_str(plan->gps_lat, sizeof(plan->gps_lat), val);
            } else if (strcmp(key, "GPS_LON") == 0) {
                copy_str(plan->gps_lon, sizeof(plan->gps_lon), val);
            } else if (strcmp(key, "CLIPBOARD_TEXT") == 0) {
                copy_str(plan->clipboard_text, sizeof(plan->clipboard_text), val);
            }
        }
        fclose(fp);
    }

    if (plan->gps_lat[0] == '\0') {
        const char *env_lat = getenv("IDROID_GPS_LAT");
        if (env_lat && env_lat[0] != '\0') {
            copy_str(plan->gps_lat, sizeof(plan->gps_lat), env_lat);
        }
    }
    if (plan->gps_lon[0] == '\0') {
        const char *env_lon = getenv("IDROID_GPS_LON");
        if (env_lon && env_lon[0] != '\0') {
            copy_str(plan->gps_lon, sizeof(plan->gps_lon), env_lon);
        }
    }
    if (plan->clipboard_text[0] == '\0') {
        const char *env_clip = getenv("IDROID_CLIPBOARD_TEXT");
        if (env_clip && env_clip[0] != '\0') {
            copy_str(plan->clipboard_text, sizeof(plan->clipboard_text), env_clip);
        }
    }
}

static id make_nsstring(const char *cstr) {
    Class cls_str = objc_getClass("NSString");
    if (!cls_str || !cstr) {
        return NULL;
    }
    SEL sel_utf8 = sel_registerName("stringWithUTF8String:");
    return ((msg_id_cstr_fn)objc_msgSend)((id)cls_str, sel_utf8, cstr);
}

static void register_app_groups(
    void *mcm_handle,
    void *cm_handle,
    const char *bundle_id,
    const char *app_groups_csv
) {
    if (!bundle_id || bundle_id[0] == '\0' || !app_groups_csv || app_groups_csv[0] == '\0') {
        return;
    }

    cm_set_cs_info_fn set_cs_info = NULL;
    if (cm_handle) {
        set_cs_info = (cm_set_cs_info_fn)dlsym(cm_handle, "container_set_code_signing_info_for_identifier");
    }
    if (!set_cs_info && mcm_handle) {
        set_cs_info = (cm_set_cs_info_fn)dlsym(mcm_handle, "container_set_code_signing_info_for_identifier");
    }
    if (!set_cs_info) {
        set_cs_info = (cm_set_cs_info_fn)dlsym(RTLD_DEFAULT, "container_set_code_signing_info_for_identifier");
    }

    xpc_dict_create_fn xpc_dict_create = (xpc_dict_create_fn)dlsym(RTLD_DEFAULT, "xpc_dictionary_create");
    xpc_array_create_fn xpc_arr_create = (xpc_array_create_fn)dlsym(RTLD_DEFAULT, "xpc_array_create");
    xpc_array_set_string_fn xpc_arr_set_str = (xpc_array_set_string_fn)dlsym(RTLD_DEFAULT, "xpc_array_set_string");
    xpc_dict_set_string_fn xpc_dict_set_str = (xpc_dict_set_string_fn)dlsym(RTLD_DEFAULT, "xpc_dictionary_set_string");
    xpc_dict_set_value_fn xpc_dict_set_val = (xpc_dict_set_value_fn)dlsym(RTLD_DEFAULT, "xpc_dictionary_set_value");
    xpc_release_fn xpc_rel = (xpc_release_fn)dlsym(RTLD_DEFAULT, "xpc_release");

    if (!set_cs_info || !xpc_dict_create || !xpc_arr_create || !xpc_arr_set_str ||
        !xpc_dict_set_str || !xpc_dict_set_val || !xpc_rel) {
        return;
    }

    xpc_object_t groups_arr = xpc_arr_create(NULL, 0);
    if (!groups_arr) {
        return;
    }

    Class cls_shared = objc_getClass("MCMSharedDataContainer");
    SEL sel_container = sel_registerName("containerWithIdentifier:createIfNecessary:existed:error:");

    const char *p = app_groups_csv;
    int group_count = 0;
    while (*p != '\0') {
        while (*p == ',' || *p == ' ' || *p == '\t') {
            p++;
        }
        if (*p == '\0') {
            break;
        }
        char token[256];
        size_t ti = 0;
        while (*p != '\0' && *p != ',' && ti + 1 < sizeof(token)) {
            token[ti++] = *p++;
        }
        while (ti > 0 && (token[ti - 1] == ' ' || token[ti - 1] == '\t')) {
            ti--;
        }
        token[ti] = '\0';
        if (token[0] != '\0') {
            xpc_arr_set_str(groups_arr, XPC_ARRAY_APPEND, token);
            group_count++;
            if (cls_shared) {
                id ns_group = make_nsstring(token);
                if (ns_group) {
                    BOOL ex = NO;
                    id err = NULL;
                    ((msg_id_id_bool_ptr_ptr_fn)objc_msgSend)(
                        (id)cls_shared, sel_container, ns_group, YES, &ex, &err
                    );
                }
            }
        }
    }

    if (group_count > 0) {
        xpc_object_t ent_dict = xpc_dict_create(NULL, NULL, 0);
        xpc_object_t outer_dict = xpc_dict_create(NULL, NULL, 0);
        if (ent_dict && outer_dict) {
            snprintf(g_app_id_val, sizeof(g_app_id_val), "IDROIDAPPS.%s", bundle_id);
            xpc_dict_set_str(ent_dict, "application-identifier", g_app_id_val);
            xpc_dict_set_val(ent_dict, "com.apple.security.application-groups", groups_arr);
            xpc_dict_set_val(outer_dict, "com.apple.MobileContainerManager.Entitlements", ent_dict);
            unsigned long long cs_rc = set_cs_info(bundle_id, outer_dict, NULL);
            snprintf(g_diag_buf, sizeof(g_diag_buf), "step3_app_groups: count=%d cs_rc=%llu", group_count, cs_rc);
            diag_log(g_diag_buf);
        }
        if (outer_dict) {
            xpc_rel(outer_dict);
        }
        if (ent_dict) {
            xpc_rel(ent_dict);
        }
    }
    xpc_rel(groups_arr);
}

static void start_gps_simulation(const char *lat_str, const char *lon_str) {
    if (!lat_str || lat_str[0] == '\0' || !lon_str || lon_str[0] == '\0') {
        return;
    }
    dlopen("/System/Library/Frameworks/CoreLocation.framework/CoreLocation", RTLD_NOW | RTLD_GLOBAL);

    double lat = strtod(lat_str, NULL);
    double lon = strtod(lon_str, NULL);

    Class cls_loc_mgr = objc_getClass("CLLocationManager");
    if (cls_loc_mgr) {
        SEL sel_set_enabled = sel_registerName("setLocationServicesEnabled:");
        ((msg_void_bool_fn)objc_msgSend)((id)cls_loc_mgr, sel_set_enabled, YES);
    }

    Class cls_loc = objc_getClass("CLLocation");
    Class cls_sim = objc_getClass("CLSimulationManager");
    if (!cls_loc || !cls_sim) {
        return;
    }

    SEL sel_alloc = sel_registerName("alloc");
    SEL sel_init = sel_registerName("init");
    SEL sel_init_lat_lon = sel_registerName("initWithLatitude:longitude:");

    id loc_alloc = ((msg_id_fn)objc_msgSend)((id)cls_loc, sel_alloc);
    id loc = loc_alloc ? ((msg_id_2double_fn)objc_msgSend)(loc_alloc, sel_init_lat_lon, lat, lon) : NULL;
    if (!loc) {
        return;
    }

    id sim_alloc = ((msg_id_fn)objc_msgSend)((id)cls_sim, sel_alloc);
    id sim = sim_alloc ? ((msg_id_fn)objc_msgSend)(sim_alloc, sel_init) : NULL;
    if (!sim) {
        return;
    }

    ((msg_void_long_fn)objc_msgSend)(sim, sel_registerName("setLocationRepeatBehavior:"), 2L);
    ((msg_void_fn)objc_msgSend)(sim, sel_registerName("clearSimulatedLocations"));
    ((msg_void_id_fn)objc_msgSend)(sim, sel_registerName("appendSimulatedLocation:"), loc);
    ((msg_void_fn)objc_msgSend)(sim, sel_registerName("flush"));
    ((msg_void_fn)objc_msgSend)(sim, sel_registerName("startLocationSimulation"));
}

int main(void) {
    mkdir("/private/var/idroid", 0755);
    diag_init();

    load_boot_plan(&g_plan);
    snprintf(
        g_diag_buf,
        sizeof(g_diag_buf),
        "plan: bundle_id=%s staged_app=%s app_name=%s app_groups=%s",
        g_plan.bundle_id[0] ? g_plan.bundle_id : "(empty)",
        g_plan.staged_app[0] ? g_plan.staged_app : "(empty)",
        g_plan.app_name[0] ? g_plan.app_name : "(empty)",
        g_plan.app_groups[0] ? g_plan.app_groups : "(empty)"
    );
    diag_log(g_diag_buf);

    if (g_plan.clipboard_text[0] != '\0') {
        mkdir("/private/var/mobile", 0755);
        mkdir("/private/var/mobile/Library", 0755);
        mkdir("/private/var/mobile/Library/Caches", 0755);
        write_atomic_file("/private/var/mobile/Library/Caches/idroid-clipboard.txt", g_plan.clipboard_text);
    }

    dlopen("/System/Library/Frameworks/Foundation.framework/Foundation", RTLD_NOW | RTLD_GLOBAL);
    dlopen("/System/Library/Frameworks/MobileCoreServices.framework/MobileCoreServices", RTLD_NOW | RTLD_GLOBAL);
    dlopen("/System/Library/Frameworks/CoreServices.framework/CoreServices", RTLD_NOW | RTLD_GLOBAL);
    void *mcm_handle = dlopen(
        "/System/Library/PrivateFrameworks/MobileContainerManager.framework/MobileContainerManager",
        RTLD_NOW | RTLD_GLOBAL
    );
    void *cm_handle = dlopen(
        "/usr/lib/system/libsystem_containermanager.dylib",
        RTLD_NOW | RTLD_GLOBAL
    );

    SEL sel_default_ws = sel_registerName("defaultWorkspace");
    SEL sel_container = sel_registerName("containerWithIdentifier:createIfNecessary:existed:error:");
    SEL sel_url = sel_registerName("url");
    SEL sel_path = sel_registerName("path");
    SEL sel_utf8 = sel_registerName("UTF8String");
    SEL sel_responds = sel_registerName("respondsToSelector:");
    SEL sel_rebuild = sel_registerName("_LSPrivateRebuildApplicationDatabasesForSystemApps:internal:user:");
    SEL sel_app_installed = sel_registerName("applicationIsInstalled:");
    SEL sel_open_bid = sel_registerName("openApplicationWithBundleID:");
    SEL sel_loc_desc = sel_registerName("localizedDescription");

    id ws = NULL;
    Class cls_mcm_bundle = NULL;
    const char *cls_mcm_name = "none";
    int step2_attempts = 0;
    for (int attempt = 0; attempt < 180; attempt++) {
        step2_attempts = attempt + 1;
        void *pool = objc_autoreleasePoolPush();
        Class cls_ws = objc_getClass("LSApplicationWorkspace");
        cls_mcm_bundle = objc_getClass("MCMAppContainer");
        if (cls_mcm_bundle) {
            cls_mcm_name = "MCMAppContainer";
        } else {
            cls_mcm_bundle = objc_getClass("MCMAppBundleContainer");
            if (cls_mcm_bundle) {
                cls_mcm_name = "MCMAppBundleContainer";
            }
        }
        if (cls_ws) {
            ws = ((msg_id_fn)objc_msgSend)((id)cls_ws, sel_default_ws);
        }
        objc_autoreleasePoolPop(pool);
        if (ws && cls_mcm_bundle) {
            break;
        }
        usleep(500000);
    }

    snprintf(
        g_diag_buf,
        sizeof(g_diag_buf),
        "step2: attempts=%d ws=%d cls_mcm=%s mcm_handle=%d cm_handle=%d",
        step2_attempts,
        ws ? 1 : 0,
        cls_mcm_name,
        mcm_handle ? 1 : 0,
        cm_handle ? 1 : 0
    );
    diag_log(g_diag_buf);

    write_atomic_file("/private/var/idroid/home-ready", "ok\n");

    /* Step 3: Install staged app bundle into MCM containers and rebuild LaunchServices DB. */
    if (g_plan.staged_app[0] != '\0' && g_plan.bundle_id[0] != '\0' && cls_mcm_bundle && ws) {
        void *pool = objc_autoreleasePoolPush();
        id ns_bid = make_nsstring(g_plan.bundle_id);
        if (ns_bid) {
            BOOL existed = NO;
            id err = NULL;
            id bundle_container = ((msg_id_id_bool_ptr_ptr_fn)objc_msgSend)(
                (id)cls_mcm_bundle, sel_container, ns_bid, YES, &existed, &err
            );
            if (bundle_container) {
                id url_obj = ((msg_id_fn)objc_msgSend)(bundle_container, sel_url);
                id path_obj = url_obj ? ((msg_id_fn)objc_msgSend)(url_obj, sel_path) : NULL;
                const char *container_path = path_obj ? ((msg_cstr_fn)objc_msgSend)(path_obj, sel_utf8) : NULL;
                snprintf(
                    g_diag_buf,
                    sizeof(g_diag_buf),
                    "step3: container_path=%s existed=%d",
                    container_path ? container_path : "(null)",
                    existed ? 1 : 0
                );
                diag_log(g_diag_buf);
                if (container_path && container_path[0] != '\0') {
                    const char *app_name = g_plan.app_name[0] != '\0' ? g_plan.app_name : "App.app";
                    snprintf(g_dst_app, sizeof(g_dst_app), "%s/%s", container_path, app_name);
                    int staged_ok = (access(g_plan.staged_app, F_OK) == 0) ? 1 : 0;
                    int rename_rc = -1;
                    int rename_err = 0;
                    if (staged_ok) {
                        if (access(g_dst_app, F_OK) == 0) {
                            snprintf(g_old_app, sizeof(g_old_app), "%s.prev", g_dst_app);
                            for (int bi = 1; bi < 64 && access(g_old_app, F_OK) == 0; bi++) {
                                snprintf(g_old_app, sizeof(g_old_app), "%s.prev%d", g_dst_app, bi);
                            }
                            rename(g_dst_app, g_old_app);
                        }
                        rename_rc = rename(g_plan.staged_app, g_dst_app);
                        rename_err = (rename_rc == 0) ? 0 : (*__error());
                    }
                    snprintf(
                        g_diag_buf,
                        sizeof(g_diag_buf),
                        "step3_rename: staged_ok=%d dst=%s rc=%d errno=%d",
                        staged_ok,
                        g_dst_app,
                        rename_rc,
                        rename_err
                    );
                    diag_log(g_diag_buf);
                }
            } else {
                const char *err_desc = "(null)";
                if (err) {
                    id desc_obj = ((msg_id_fn)objc_msgSend)(err, sel_loc_desc);
                    const char *tmp = desc_obj ? ((msg_cstr_fn)objc_msgSend)(desc_obj, sel_utf8) : NULL;
                    if (tmp) {
                        err_desc = tmp;
                    }
                }
                snprintf(
                    g_diag_buf,
                    sizeof(g_diag_buf),
                    "step3: container_path=(null) err=%s",
                    err_desc
                );
                diag_log(g_diag_buf);
            }

            Class cls_mcm_data = objc_getClass("MCMAppDataContainer");
            id data_container = NULL;
            BOOL data_ex = NO;
            if (cls_mcm_data) {
                id data_err = NULL;
                data_container = ((msg_id_id_bool_ptr_ptr_fn)objc_msgSend)(
                    (id)cls_mcm_data, sel_container, ns_bid, YES, &data_ex, &data_err
                );
            }
            snprintf(
                g_diag_buf,
                sizeof(g_diag_buf),
                "step3_data: cls=%d created=%d existed=%d",
                cls_mcm_data ? 1 : 0,
                data_container ? 1 : 0,
                data_ex ? 1 : 0
            );
            diag_log(g_diag_buf);

            register_app_groups(mcm_handle, cm_handle, g_plan.bundle_id, g_plan.app_groups);

            BOOL rebuilt_sys = NO;
            BOOL installed_sys = NO;
            BOOL rebuilt_user = NO;
            BOOL installed_user = NO;
            BOOL can_rebuild = ((msg_bool_sel_fn)objc_msgSend)(ws, sel_responds, sel_rebuild);
            BOOL can_check_installed = ((msg_bool_sel_fn)objc_msgSend)(ws, sel_responds, sel_app_installed);
            if (can_rebuild) {
                rebuilt_sys = ((msg_bool_3bool_fn)objc_msgSend)(ws, sel_rebuild, YES, NO, NO);
            }
            if (can_check_installed) {
                installed_sys = ((msg_bool_id_fn)objc_msgSend)(ws, sel_app_installed, ns_bid);
            }
            if (!installed_sys && can_rebuild) {
                rebuilt_user = ((msg_bool_3bool_fn)objc_msgSend)(ws, sel_rebuild, YES, NO, YES);
                if (can_check_installed) {
                    installed_user = ((msg_bool_id_fn)objc_msgSend)(ws, sel_app_installed, ns_bid);
                }
            }
            snprintf(
                g_diag_buf,
                sizeof(g_diag_buf),
                "step3_ls: can_rebuild=%d rebuilt_sys=%d installed_sys=%d rebuilt_user=%d installed_user=%d",
                can_rebuild ? 1 : 0,
                rebuilt_sys ? 1 : 0,
                installed_sys ? 1 : 0,
                rebuilt_user ? 1 : 0,
                installed_user ? 1 : 0
            );
            diag_log(g_diag_buf);
        }
        objc_autoreleasePoolPop(pool);
    }

    /* Step 4: Configure simulated GPS location if coordinates were provided. */
    if (g_plan.gps_lat[0] != '\0' && g_plan.gps_lon[0] != '\0') {
        void *pool = objc_autoreleasePoolPush();
        start_gps_simulation(g_plan.gps_lat, g_plan.gps_lon);
        objc_autoreleasePoolPop(pool);
    }

    /* Step 5: Launch target app in foreground and verify via SpringBoardServices (up to 30s). */
    void *sbs_handle = dlopen(
        "/System/Library/PrivateFrameworks/SpringBoardServices.framework/SpringBoardServices",
        RTLD_NOW | RTLD_GLOBAL
    );
    sbs_frontmost_fn sbs_frontmost = NULL;
    if (sbs_handle) {
        sbs_frontmost = (sbs_frontmost_fn)dlsym(sbs_handle, "SBSCopyFrontmostApplicationDisplayIdentifier");
    }
    if (!sbs_frontmost) {
        sbs_frontmost = (sbs_frontmost_fn)dlsym(RTLD_DEFAULT, "SBSCopyFrontmostApplicationDisplayIdentifier");
    }
    cf_release_fn cf_release = (cf_release_fn)dlsym(RTLD_DEFAULT, "CFRelease");
    snprintf(
        g_diag_buf,
        sizeof(g_diag_buf),
        "step5_init: sbs_handle=%d sbs_frontmost=%d cf_release=%d",
        sbs_handle ? 1 : 0,
        sbs_frontmost ? 1 : 0,
        cf_release ? 1 : 0
    );
    diag_log(g_diag_buf);

    g_frontmost_buf[0] = '\0';
    BOOL launched = NO;
    BOOL foreground_verified = NO;
    int step5_attempts = 0;
    if (g_plan.bundle_id[0] != '\0' && ws) {
        for (int attempt = 0; attempt < 60; attempt++) {
            step5_attempts = attempt + 1;
            void *pool = objc_autoreleasePoolPush();
            if (attempt == 0 || !launched || (attempt % 4) == 0) {
                id ns_bid = make_nsstring(g_plan.bundle_id);
                if (ns_bid) {
                    launched = ((msg_bool_id_fn)objc_msgSend)(ws, sel_open_bid, ns_bid);
                }
            }
            if (sbs_frontmost) {
                id front_obj = sbs_frontmost();
                if (front_obj) {
                    const char *front_cstr = ((msg_cstr_fn)objc_msgSend)(front_obj, sel_utf8);
                    copy_str(g_frontmost_buf, sizeof(g_frontmost_buf), front_cstr);
                    if (cf_release) {
                        cf_release(front_obj);
                    }
                } else {
                    g_frontmost_buf[0] = '\0';
                }
            }
            objc_autoreleasePoolPop(pool);

            if (sbs_frontmost && launched && strcmp(g_frontmost_buf, g_plan.bundle_id) == 0) {
                foreground_verified = YES;
                break;
            }
            if (!sbs_frontmost && launched) {
                foreground_verified = YES;
                break;
            }
            usleep(500000);
        }
    }

    snprintf(
        g_diag_buf,
        sizeof(g_diag_buf),
        "step5_done: attempts=%d launched=%d foreground_verified=%d frontmost=%s",
        step5_attempts,
        launched ? 1 : 0,
        foreground_verified ? 1 : 0,
        g_frontmost_buf[0] ? g_frontmost_buf : "(none)"
    );
    diag_log(g_diag_buf);

    if (foreground_verified) {
        usleep(1500000);
    }

    /* Step 6: Signal readiness atomically and service live host automation requests. */
    diag_log("step6: writing boot-ready");
    write_atomic_file("/private/var/idroid/boot-ready", "ok\n");
    Class cls_nsurl = objc_getClass("NSURL");
    SEL sel_url_str = sel_registerName("URLWithString:");
    SEL sel_open_url = sel_registerName("openURL:");
    for (;;) {
        if (access("/private/var/idroid/cmd-request.env", F_OK) == 0) {
            void *pool = objc_autoreleasePoolPush();
            FILE *cfp = fopen("/private/var/idroid/cmd-request.env", "rb");
            char req_url[1024];
            char req_clip[1024];
            req_url[0] = '\0';
            req_clip[0] = '\0';
            if (cfp) {
                while (fgets(g_line, (int)sizeof(g_line), cfp) != NULL) {
                    trim_crlf(g_line);
                    char *eq = strchr(g_line, '=');
                    if (!eq) {
                        continue;
                    }
                    *eq = '\0';
                    if (strcmp(g_line, "OPEN_URL") == 0) {
                        copy_str(req_url, sizeof(req_url), eq + 1);
                    } else if (strcmp(g_line, "CLIPBOARD_TEXT") == 0) {
                        copy_str(req_clip, sizeof(req_clip), eq + 1);
                    }
                }
                fclose(cfp);
            }
            unlink("/private/var/idroid/cmd-request.env");
            BOOL url_ok = NO;
            if (req_url[0] != '\0' && ws && cls_nsurl) {
                id ns_u_str = make_nsstring(req_url);
                id ns_u = ns_u_str ? ((msg_id_id_fn_compat)objc_msgSend)((id)cls_nsurl, sel_url_str, ns_u_str) : NULL;
                if (ns_u && ((msg_bool_sel_fn)objc_msgSend)(ws, sel_responds, sel_open_url)) {
                    url_ok = ((msg_bool_id_fn)objc_msgSend)(ws, sel_open_url, ns_u);
                }
            }
            if (req_clip[0] != '\0') {
                write_atomic_file("/private/var/mobile/Library/Caches/idroid-clipboard.txt", req_clip);
            }
            if (sbs_frontmost) {
                id f_obj = sbs_frontmost();
                if (f_obj) {
                    const char *fc = ((msg_cstr_fn)objc_msgSend)(f_obj, sel_utf8);
                    copy_str(g_frontmost_buf, sizeof(g_frontmost_buf), fc);
                    if (cf_release) {
                        cf_release(f_obj);
                    }
                }
            }
            snprintf(
                g_diag_buf,
                sizeof(g_diag_buf),
                "{\"ok\":true,\"url_opened\":%s,\"frontmost\":\"%s\"}\n",
                url_ok ? "true" : "false",
                g_frontmost_buf[0] ? g_frontmost_buf : ""
            );
            write_atomic_file("/private/var/idroid/cmd-response.json", g_diag_buf);
            objc_autoreleasePoolPop(pool);
        }
        usleep(250000);
    }
    return 0;
}
