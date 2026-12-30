/*
 * Thread-safe Private-CA LD_PRELOAD trust shim for stock Loona 1.2.82.MII_app.
 *
 * Why this exists:
 *   1. MII_app's HttpsBase::sslctx_function() calls FM1230::ssl_ctx_load_cert(),
 *      which constructs a fresh OpenSSL X509_STORE containing ONLY KEYI's root
 *      and intermediate CAs from the FM1230 secure element and calls
 *      SSL_CTX_set_cert_store(ctx, store) — ignoring /etc/ssl/certs.
 *   2. Robot libcurl 8.4.0 (libcurl.so.4.8.0 + OpenSSL 1.1.1a) loads CA bundles
 *      via X509_STORE_load_locations() and SSL_CTX_set_cert_store() / SSL_CTX_new().
 *   3. Other SDK paths may call SSL_CTX_load_verify_locations(),
 *      SSL_CTX_set_default_verify_paths(), or X509_STORE_set_default_paths().
 *
 * What this shim does (minimal & safe):
 *   - Interposes ALL 6 OpenSSL CA-store entrypoints above and appends ONLY your
 *     local Private Root CA (/userdata/loona_api_poc/loona_local_ca.pem, or env
 *     LOONA_LOCAL_CA) into the X509_STORE, cleanly popping duplicate-cert errors
 *     via ERR_set_mark() / ERR_pop_to_mark() so OpenSSL's error stack stays clean.
 *   - Uses pthread_once() so multi-threaded MII_app boot is race-free.
 *   - Honors instant kill-switches: if /userdata/loona_api_poc/SAFE_MODE exists
 *     OR env LOONA_SAFE_MODE=1 is set, acts as a complete transparent no-op.
 *   - Preserves ALL existing verification callbacks, strict hostname checks
 *     (CURLOPT_SSL_VERIFYHOST=2), and KEYI CA anchors; rejects unrelated CAs.
 *   - Zero link-time dependency on libssl/libcrypto (resolved via dlsym at
 *     runtime); targets robot glibc 2.28 (GLIBC_2.17 symbols only).
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <pthread.h>
#include <stddef.h>
#include <stdlib.h>
#include <unistd.h>

typedef struct ssl_ctx_st SSL_CTX;
typedef struct ssl_method_st SSL_METHOD;
typedef struct x509_store_st X509_STORE;
typedef struct x509_st X509;
typedef struct bio_st BIO;

typedef BIO *(*bio_new_mem_buf_fn)(const void *, int);
typedef void (*bio_free_fn)(BIO *);
typedef X509 *(*pem_read_bio_x509_fn)(BIO *, X509 **, void *, void *);
typedef int (*x509_store_add_cert_fn)(X509_STORE *, X509 *);
typedef X509_STORE *(*ssl_ctx_get_cert_store_fn)(const SSL_CTX *);
typedef int (*err_mark_fn)(void);
typedef void (*err_clear_fn)(void);

typedef SSL_CTX *(*ssl_ctx_new_fn)(const SSL_METHOD *);
typedef void (*set_cert_store_fn)(SSL_CTX *, X509_STORE *);
typedef int (*load_verify_loc_fn)(SSL_CTX *, const char *, const char *);
typedef int (*set_default_verify_fn)(SSL_CTX *);
typedef int (*x509_store_load_loc_fn)(X509_STORE *, const char *, const char *);
typedef int (*x509_store_set_default_fn)(X509_STORE *);

#define MAX_CA_CERTS 8
#define CA_BUF_SIZE  32768

static pthread_once_t g_init_once = PTHREAD_ONCE_INIT;
static int g_safe_mode = 0;
static X509 *g_ca_certs[MAX_CA_CERTS];
static int g_ca_count = 0;

static ssl_ctx_new_fn g_real_ssl_ctx_new = NULL;
static set_cert_store_fn g_real_set_cert_store = NULL;
static load_verify_loc_fn g_real_load_verify_loc = NULL;
static set_default_verify_fn g_real_set_default_verify = NULL;
static x509_store_load_loc_fn g_real_store_load_loc = NULL;
static x509_store_set_default_fn g_real_store_set_default = NULL;

static x509_store_add_cert_fn g_x509_store_add_cert = NULL;
static ssl_ctx_get_cert_store_fn g_ssl_ctx_get_cert_store = NULL;
static err_mark_fn g_err_set_mark = NULL;
static err_mark_fn g_err_pop_to_mark = NULL;
static err_mark_fn g_err_clear_last_mark = NULL;
static err_clear_fn g_err_clear_error = NULL;

static void shim_log(const char *msg)
{
    int fd = open("/tmp/mii_local_ca.log", O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0)
        return;
    size_t n = 0;
    while (msg[n])
        n++;
    ssize_t w = write(fd, msg, n);
    (void)w;
    w = write(fd, "\n", 1);
    (void)w;
    close(fd);
}

static void *resolve_sym(void *ssl_h, void *crypto_h, const char *name)
{
    void *sym = NULL;
    if (ssl_h)
        sym = dlsym(ssl_h, name);
    if (!sym && crypto_h)
        sym = dlsym(crypto_h, name);
    if (!sym)
        sym = dlsym(RTLD_NEXT, name);
    return sym;
}

static void init_shim(void)
{
    void *ssl_h = dlopen("libssl.so.1.1", RTLD_LAZY | RTLD_NOLOAD);
    if (!ssl_h)
        ssl_h = dlopen("libssl.so.3", RTLD_LAZY | RTLD_NOLOAD);
    void *crypto_h = dlopen("libcrypto.so.1.1", RTLD_LAZY | RTLD_NOLOAD);
    if (!crypto_h)
        crypto_h = dlopen("libcrypto.so.3", RTLD_LAZY | RTLD_NOLOAD);

    g_real_ssl_ctx_new = (ssl_ctx_new_fn)resolve_sym(ssl_h, crypto_h, "SSL_CTX_new");
    g_real_set_cert_store = (set_cert_store_fn)resolve_sym(ssl_h, crypto_h, "SSL_CTX_set_cert_store");
    g_real_load_verify_loc = (load_verify_loc_fn)resolve_sym(ssl_h, crypto_h, "SSL_CTX_load_verify_locations");
    g_real_set_default_verify = (set_default_verify_fn)resolve_sym(ssl_h, crypto_h, "SSL_CTX_set_default_verify_paths");
    g_real_store_load_loc = (x509_store_load_loc_fn)resolve_sym(crypto_h, ssl_h, "X509_STORE_load_locations");
    g_real_store_set_default = (x509_store_set_default_fn)resolve_sym(crypto_h, ssl_h, "X509_STORE_set_default_paths");

    g_x509_store_add_cert = (x509_store_add_cert_fn)resolve_sym(crypto_h, ssl_h, "X509_STORE_add_cert");
    g_ssl_ctx_get_cert_store = (ssl_ctx_get_cert_store_fn)resolve_sym(ssl_h, crypto_h, "SSL_CTX_get_cert_store");
    g_err_set_mark = (err_mark_fn)resolve_sym(crypto_h, ssl_h, "ERR_set_mark");
    g_err_pop_to_mark = (err_mark_fn)resolve_sym(crypto_h, ssl_h, "ERR_pop_to_mark");
    g_err_clear_last_mark = (err_mark_fn)resolve_sym(crypto_h, ssl_h, "ERR_clear_last_mark");
    g_err_clear_error = (err_clear_fn)resolve_sym(crypto_h, ssl_h, "ERR_clear_error");

    /* Check kill switches */
    const char *sm_env = getenv("LOONA_SAFE_MODE");
    if ((sm_env && sm_env[0] == '1') || access("/userdata/loona_api_poc/SAFE_MODE", F_OK) == 0) {
        g_safe_mode = 1;
        shim_log("safe_mode_active_noop");
        return;
    }

    const char *ca_path = getenv("LOONA_LOCAL_CA");
    if (!ca_path || !*ca_path)
        ca_path = "/userdata/loona_api_poc/loona_local_ca.pem";

    int fd = open(ca_path, O_RDONLY);
    if (fd < 0) {
        shim_log("ca_file_missing_noop");
        return;
    }

    char buf[CA_BUF_SIZE];
    ssize_t total = 0;
    while (total < (ssize_t)(sizeof(buf) - 1)) {
        ssize_t r = read(fd, buf + total, sizeof(buf) - 1 - (size_t)total);
        if (r <= 0)
            break;
        total += r;
    }
    close(fd);
    if (total <= 0) {
        shim_log("ca_file_empty");
        return;
    }
    buf[total] = '\0';

    bio_new_mem_buf_fn bio_new = (bio_new_mem_buf_fn)resolve_sym(crypto_h, ssl_h, "BIO_new_mem_buf");
    bio_free_fn bio_free = (bio_free_fn)resolve_sym(crypto_h, ssl_h, "BIO_free");
    pem_read_bio_x509_fn pem_read = (pem_read_bio_x509_fn)resolve_sym(crypto_h, ssl_h, "PEM_read_bio_X509");
    if (!bio_new || !pem_read || !g_x509_store_add_cert) {
        shim_log("resolve_crypto_syms_failed");
        return;
    }

    BIO *bio = bio_new(buf, (int)total);
    if (!bio) {
        shim_log("bio_new_failed");
        return;
    }

    while (g_ca_count < MAX_CA_CERTS) {
        X509 *cert = pem_read(bio, NULL, NULL, NULL);
        if (!cert)
            break;
        g_ca_certs[g_ca_count++] = cert;
    }
    if (bio_free)
        bio_free(bio);

    if (g_ca_count > 0)
        shim_log("local_ca_loaded");
    else
        shim_log("local_ca_pem_parse_failed");
}

static void inject_ca_into_store(X509_STORE *store)
{
    if (g_safe_mode || !store || !g_x509_store_add_cert || g_ca_count <= 0)
        return;
    for (int i = 0; i < g_ca_count; i++) {
        if (g_err_set_mark)
            g_err_set_mark();
        int ok = g_x509_store_add_cert(store, g_ca_certs[i]);
        if (g_err_pop_to_mark) {
            if (!ok)
                g_err_pop_to_mark();
            else if (g_err_clear_last_mark)
                g_err_clear_last_mark();
        } else if (!ok && g_err_clear_error) {
            g_err_clear_error();
        }
    }
}

SSL_CTX *SSL_CTX_new(const SSL_METHOD *meth)
{
    pthread_once(&g_init_once, init_shim);
    if (!g_real_ssl_ctx_new)
        return NULL;
    SSL_CTX *ctx = g_real_ssl_ctx_new(meth);
    if (ctx && !g_safe_mode && g_ssl_ctx_get_cert_store) {
        inject_ca_into_store(g_ssl_ctx_get_cert_store(ctx));
    }
    return ctx;
}

void SSL_CTX_set_cert_store(SSL_CTX *ctx, X509_STORE *store)
{
    pthread_once(&g_init_once, init_shim);
    inject_ca_into_store(store);
    if (g_real_set_cert_store)
        g_real_set_cert_store(ctx, store);
}

int X509_STORE_load_locations(X509_STORE *store, const char *file, const char *dir)
{
    pthread_once(&g_init_once, init_shim);
    int r = g_real_store_load_loc ? g_real_store_load_loc(store, file, dir) : 0;
    if (!g_safe_mode && store) {
        inject_ca_into_store(store);
        if (r == 0 && g_ca_count > 0)
            r = 1;
    }
    return r;
}

int X509_STORE_set_default_paths(X509_STORE *store)
{
    pthread_once(&g_init_once, init_shim);
    int r = g_real_store_set_default ? g_real_store_set_default(store) : 0;
    if (!g_safe_mode && store) {
        inject_ca_into_store(store);
        if (r == 0 && g_ca_count > 0)
            r = 1;
    }
    return r;
}

int SSL_CTX_load_verify_locations(SSL_CTX *ctx, const char *CAfile, const char *CApath)
{
    pthread_once(&g_init_once, init_shim);
    int r = g_real_load_verify_loc ? g_real_load_verify_loc(ctx, CAfile, CApath) : 0;
    if (!g_safe_mode && ctx && g_ssl_ctx_get_cert_store) {
        inject_ca_into_store(g_ssl_ctx_get_cert_store(ctx));
        if (r == 0 && g_ca_count > 0)
            r = 1;
    }
    return r;
}

int SSL_CTX_set_default_verify_paths(SSL_CTX *ctx)
{
    pthread_once(&g_init_once, init_shim);
    int r = g_real_set_default_verify ? g_real_set_default_verify(ctx) : 0;
    if (!g_safe_mode && ctx && g_ssl_ctx_get_cert_store) {
        inject_ca_into_store(g_ssl_ctx_get_cert_store(ctx));
        if (r == 0 && g_ca_count > 0)
            r = 1;
    }
    return r;
}
