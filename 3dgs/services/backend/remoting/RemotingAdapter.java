import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.ProxySelector;
import java.net.SocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;
import org.apache.rocketmq.acl.common.AclClientRPCHook;
import org.apache.rocketmq.acl.common.SessionCredentials;
import org.apache.rocketmq.client.ClientConfig;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.message.Message;
import org.apache.rocketmq.remoting.RPCHook;
import org.apache.rocketmq.remoting.netty.TlsSystemConfig;
import org.apache.rocketmq.remoting.protocol.heartbeat.MessageModel;

public final class RemotingAdapter {
    private static final Pattern KEY = Pattern.compile("[A-Za-z0-9_-]{1,100}");
    private static final int MAX_BODY = 256 * 1024;
    private static final String LOOPBACK = "127.0.0.1";
    private static final HttpClient HTTP = HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(Duration.ofSeconds(2))
            .followRedirects(HttpClient.Redirect.NEVER)
            .proxy(new ProxySelector() {
                @Override public List<Proxy> select(URI target) { return List.of(Proxy.NO_PROXY); }
                @Override public void connectFailed(URI target, SocketAddress addr, IOException error) {}
            }).build();

    private RemotingAdapter() {}

    private static String env(String suffix) {
        String value = System.getenv("GSPLAT_MQ_" + suffix);
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException("Missing GSPLAT_MQ_" + suffix);
        }
        return value;
    }

    private static String id(String suffix) {
        String value = env(suffix);
        if (!KEY.matcher(value).matches()) {
            throw new IllegalArgumentException("Invalid GSPLAT_MQ_" + suffix);
        }
        return value;
    }

    private static void configure(ClientConfig client, String endpoint, boolean tls, String instance) {
        client.setNamesrvAddr(endpoint);
        client.setUseTLS(tls);
        client.setVipChannelEnabled(false);
        client.setInstanceName(instance);
    }

    private static boolean deliver(
            String base, String kind, String token, String key, byte[] body, boolean broadcast) {
        if (key == null || !KEY.matcher(key).matches() || body == null || body.length > MAX_BODY) {
            return false;
        }
        HttpRequest request = HttpRequest.newBuilder(URI.create(base + "/_remoting/" + kind + "/" + key))
                .timeout(Duration.ofSeconds(4))
                .header("Authorization", "Bearer " + token)
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofByteArray(body)).build();
        // Broadcast failures are not recovered by normal cluster redelivery.
        // Retry transient local failures before returning to the client.
        for (int i = 0; i < (broadcast ? 3 : 1); i++) {
            try {
                int status = HTTP.send(request, HttpResponse.BodyHandlers.discarding()).statusCode();
                if (status == 204) {
                    return true;
                }
                if (status >= 400 && status < 500) {
                    return false;
                }
            } catch (IOException error) {
                // The remote message remains unacknowledged in clustering mode.
            } catch (InterruptedException error) {
                Thread.currentThread().interrupt();
                return false;
            }
        }
        return false;
    }

    private static DefaultMQPushConsumer consumer(
            String group, RPCHook hook, String topic, String endpoint, boolean tls,
            String instance, String bridge, String token, boolean broadcast) throws Exception {
        DefaultMQPushConsumer consumer = new DefaultMQPushConsumer(group, hook);
        configure(consumer, endpoint, tls, instance);
        consumer.setMessageModel(broadcast ? MessageModel.BROADCASTING : MessageModel.CLUSTERING);
        consumer.setConsumeThreadMin(1);
        consumer.setConsumeThreadMax(2);
        consumer.setConsumeMessageBatchMaxSize(1);
        consumer.subscribe(topic, "*");
        String kind = broadcast ? "cancellations" : "tasks";
        consumer.registerMessageListener((MessageListenerConcurrently) (messages, context) -> {
            boolean accepted = messages.size() == 1
                    && deliver(bridge, kind, token, messages.get(0).getKeys(),
                            messages.get(0).getBody(), broadcast);
            return accepted ? ConsumeConcurrentlyStatus.CONSUME_SUCCESS : ConsumeConcurrentlyStatus.RECONSUME_LATER;
        });
        return consumer;
    }

    private static void publish(HttpExchange exchange, DefaultMQProducer producer, String topic, byte[] token)
            throws IOException {
        int status;
        try {
            String path = exchange.getRequestURI().getRawPath();
            String key = path.substring("/results/".length());
            String authorization = exchange.getRequestHeaders().getFirst("Authorization");
            if (!exchange.getRequestMethod().equals("POST") || !KEY.matcher(key).matches()
                    || exchange.getRequestURI().getRawQuery() != null) {
                status = 400;
            } else if (authorization == null
                    || !MessageDigest.isEqual(token, authorization.getBytes(StandardCharsets.UTF_8))) {
                status = 401;
            } else {
                byte[] body = exchange.getRequestBody().readNBytes(MAX_BODY + 1);
                if (body.length == 0 || body.length > MAX_BODY) {
                    status = 413;
                } else {
                    Message message = new Message(topic, body);
                    message.setKeys(key);
                    status = producer.send(message, 5000).getSendStatus() == SendStatus.SEND_OK ? 204 : 503;
                }
            }
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            status = 503;
        } catch (Exception error) {
            status = 503;
        }
        try (exchange) {
            exchange.sendResponseHeaders(status, -1);
        }
    }

    public static void main(String[] args) throws Exception {
        String endpoint = env("REMOTING_ENDPOINT");
        if (!endpoint.matches("[A-Za-z0-9.-]+:[0-9]{1,5}")
                || Integer.parseInt(endpoint.split(":")[1]) < 1
                || Integer.parseInt(endpoint.split(":")[1]) > 65535) {
            throw new IllegalArgumentException("Invalid Remoting endpoint");
        }
        String transport = env("REMOTING_TLS").toLowerCase(Locale.ROOT);
        if (!List.of("true", "false").contains(transport)) {
            throw new IllegalArgumentException("Set Remoting TLS explicitly");
        }
        boolean tls = Boolean.parseBoolean(transport);
        if (tls) {
            if (TlsSystemConfig.tlsTestModeEnable || !TlsSystemConfig.tlsClientAuthServer
                    || TlsSystemConfig.tlsClientTrustCertPath == null) {
                throw new IllegalArgumentException("Configure a verified Remoting TLS trust certificate");
            }
        } else if (!endpoint.startsWith(LOOPBACK + ":")) {
            throw new IllegalArgumentException("Plaintext Remoting must use a private loopback endpoint");
        }
        String token = env("REMOTING_TOKEN");
        int bridgePort = Integer.parseInt(env("CALLBACK_PORT"));
        int adapterPort = Integer.parseInt(env("REMOTING_PORT"));
        if (token.length() < 32 || adapterPort == bridgePort || adapterPort < 1
                || adapterPort > 65535 || bridgePort < 1 || bridgePort > 65535) {
            throw new IllegalArgumentException("Invalid loopback bridge configuration");
        }
        String task = id("TASK_TOPIC"), result = id("RESULT_TOPIC"), cancel = id("CANCEL_TOPIC");
        String taskGroup = id("TASK_GROUP"), cancelGroup = id("CANCEL_GROUP");
        if (task.equals(result) || task.equals(cancel) || result.equals(cancel) || taskGroup.equals(cancelGroup)) {
            throw new IllegalArgumentException("Use distinct task, result and cancellation topics and consumer groups");
        }
        String instance = id("REMOTING_INSTANCE");
        String bridge = "http://" + LOOPBACK + ":" + bridgePort;
        RPCHook hook = new AclClientRPCHook(new SessionCredentials(env("USERNAME"), env("PASSWORD")));
        DefaultMQProducer producer = new DefaultMQProducer(id("REMOTING_PRODUCER_GROUP"), hook);
        configure(producer, endpoint, tls, instance + "-result");
        producer.setRetryTimesWhenSendFailed(0); // The durable Python outbox owns retries.
        DefaultMQPushConsumer tasks = consumer(taskGroup, hook, task, endpoint, tls,
                instance + "-task", bridge, token, false);
        DefaultMQPushConsumer cancellations = consumer(cancelGroup, hook, cancel, endpoint, tls,
                instance + "-cancel", bridge, token, true);
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getByName(LOOPBACK), adapterPort), 16);
        byte[] bearer = ("Bearer " + token).getBytes(StandardCharsets.UTF_8);
        server.createContext("/results/", exchange -> publish(exchange, producer, result, bearer));
        ExecutorService executor = Executors.newFixedThreadPool(2);
        server.setExecutor(executor);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            server.stop(0);
            executor.shutdownNow();
            cancellations.shutdown();
            tasks.shutdown();
            producer.shutdown();
        }));
        producer.start();
        server.start();
        cancellations.start();
        tasks.start();
        System.out.println("Remoting adapter started");
        new CountDownLatch(1).await();
    }
}
