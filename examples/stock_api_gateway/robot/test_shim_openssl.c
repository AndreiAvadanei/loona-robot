/*
 * Verification harness replicating stock 1.2.82.MII_app TLS validation paths:
 *   1) FM1230 custom X509_STORE pattern (SSL_CTX_set_cert_store + verify_callback + hostname check)
 *   2) libcurl VERIFYPEER=1 + VERIFYHOST=2 pattern (SSL_CTX_load_verify_locations)
 *   3) 16-thread concurrent SSL_CTX_set_cert_store stress test
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <openssl/x509v3.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static int mii_verify_cb(int preverify_ok, X509_STORE_CTX *ctx)
{
    if (preverify_ok)
        return 1;
    int err = X509_STORE_CTX_get_error(ctx);
    if (err == X509_V_ERR_CERT_NOT_YET_VALID || err == X509_V_ERR_CERT_HAS_EXPIRED)
        return 1;
    return 0;
}

static int test_fm1230_connect(const char *ip, int port, const char *sni_host, const char *expect_host)
{
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return 10;

    SSL_CTX_set_min_proto_version(ctx, TLS1_2_VERSION);
    X509_STORE *store = X509_STORE_new();
    SSL_CTX_set_cert_store(ctx, store);
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER | SSL_VERIFY_FAIL_IF_NO_PEER_CERT, mii_verify_cb);

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    inet_pton(AF_INET, ip, &sa.sin_addr);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        SSL_CTX_free(ctx);
        return 11;
    }

    SSL *ssl = SSL_new(ctx);
    SSL_set_fd(ssl, fd);
    SSL_set_tlsext_host_name(ssl, sni_host);
    X509_VERIFY_PARAM *param = SSL_get0_param(ssl);
    X509_VERIFY_PARAM_set_hostflags(param, X509_CHECK_FLAG_NO_PARTIAL_WILDCARDS);
    X509_VERIFY_PARAM_set1_host(param, expect_host, strlen(expect_host));

    int r = SSL_connect(ssl);
    long vr = SSL_get_verify_result(ssl);
    if (r == 1 && vr == X509_V_OK) {
        const char *req = "POST /ping HTTP/1.1\r\nHost: euloona.keyirobot.cn\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        SSL_write(ssl, req, (int)strlen(req));
        char buf[256];
        int n = SSL_read(ssl, buf, sizeof(buf) - 1);
        if (n > 0) {
            buf[n] = '\0';
            if (strstr(buf, "\"pong\"") != NULL) {
                SSL_shutdown(ssl);
                SSL_free(ssl);
                close(fd);
                SSL_CTX_free(ctx);
                return 0;
            }
        }
        SSL_free(ssl);
        close(fd);
        SSL_CTX_free(ctx);
        return 12;
    }

    SSL_free(ssl);
    close(fd);
    SSL_CTX_free(ctx);
    return (int)(vr ? vr : 13);
}

static int test_default_verify_connect(const char *ip, int port, const char *host)
{
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return 20;
    SSL_CTX_load_verify_locations(ctx, "/etc/ssl/certs/ca-certificates.crt", NULL);
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);

    int fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in sa;
    memset(&sa, 0, sizeof(sa));
    sa.sin_family = AF_INET;
    sa.sin_port = htons((uint16_t)port);
    inet_pton(AF_INET, ip, &sa.sin_addr);
    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        SSL_CTX_free(ctx);
        return 21;
    }

    SSL *ssl = SSL_new(ctx);
    SSL_set_fd(ssl, fd);
    SSL_set_tlsext_host_name(ssl, host);
    X509_VERIFY_PARAM *param = SSL_get0_param(ssl);
    X509_VERIFY_PARAM_set1_host(param, host, strlen(host));

    int r = SSL_connect(ssl);
    long vr = SSL_get_verify_result(ssl);
    SSL_free(ssl);
    close(fd);
    SSL_CTX_free(ctx);
    return (r == 1 && vr == X509_V_OK) ? 0 : (int)(vr ? vr : 22);
}

static void *thread_hammer(void *arg)
{
    (void)arg;
    for (int i = 0; i < 64; i++) {
        SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
        if (!ctx) return (void *)1;
        X509_STORE *store = X509_STORE_new();
        SSL_CTX_set_cert_store(ctx, store);
        SSL_CTX_free(ctx);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    if (argc < 5) {
        fprintf(stderr, "Usage: %s <fm1230|default|threads> <ip> <port> <sni_host> [expect_host]\n", argv[0]);
        return 2;
    }
    const char *mode = argv[1];
    const char *ip = argv[2];
    int port = atoi(argv[3]);
    const char *sni = argv[4];
    const char *expect = argc >= 6 ? argv[5] : sni;

    if (strcmp(mode, "threads") == 0) {
        pthread_t th[16];
        for (int i = 0; i < 16; i++)
            pthread_create(&th[i], NULL, thread_hammer, NULL);
        for (int i = 0; i < 16; i++)
            pthread_join(th[i], NULL);
        printf("THREADS_OK\n");
        return 0;
    }
    if (strcmp(mode, "default") == 0) {
        int rc = test_default_verify_connect(ip, port, sni);
        printf("DEFAULT_RC=%d\n", rc);
        return rc == 0 ? 0 : 1;
    }
    int rc = test_fm1230_connect(ip, port, sni, expect);
    printf("FM1230_RC=%d\n", rc);
    return rc == 0 ? 0 : 1;
}
