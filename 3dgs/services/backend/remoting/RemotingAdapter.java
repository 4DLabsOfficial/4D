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
import java.util.concurrent.TimeUnit;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;
import org.apache.rocketmq.acl.common.AclClientRPCHook;
import org.apache.rocketmq.acl.common.SessionCredentials;
import org.apache.rocketmq.client.ClientConfig;
import org.apache.rocketmq.client.consumer.DefaultMQPullConsumer;
import org.apache.rocketmq.client.consumer.PullStatus;
import org.apache.rocketmq.client.consumer.store.RemoteBrokerOffsetStore;
import org.apache.rocketmq.client.impl.MQClientManager;
import org.apache.rocketmq.common.message.MessageQueue;
import org.apache.rocketmq.client.consumer.DefaultMQPushConsumer;
import org.apache.rocketmq.client.consumer.listener.ConsumeConcurrentlyStatus;
import org.apache.rocketmq.client.consumer.listener.MessageListenerConcurrently;
import org.apache.rocketmq.client.producer.DefaultMQProducer;
import org.apache.rocketmq.client.producer.SendStatus;
import org.apache.rocketmq.common.ServiceState;
import org.apache.rocketmq.common.message.Message;
import org.apache.rocketmq.remoting.RPCHook;
import org.apache.rocketmq.remoting.netty.TlsSystemConfig;
import org.apache.rocketmq.remoting.protocol.RemotingCommand;
import org.apache.rocketmq.remoting.protocol.heartbeat.MessageModel;

public final class RemotingAdapter {
    private static final Pattern KEY = Pattern.compile("[A-Za-z0-9_-]{1,100}");
    private static final Pattern PRIVATE_ROUTE = Pattern.compile("/?127\\.0\\.0\\.1:[0-9]{1,5}");
    private static final int MAX_BODY = 256 * 1024;
    private static final String LOOPBACK = "127.0.0.1";
    private static final String SUPPORTED_SDK = "5.5.1";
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

    static RPCHook credentials(SessionCredentials credentials, boolean tls) {
        return new AclClientRPCHook(credentials) {
            @Override public void doBeforeRequest(String remote, RemotingCommand request) {
                // A loopback proxy can return a different address for the next RPC.
                // Never attach ACL authentication to a plaintext route off loopback.
                if (!tls && (remote == null || !PRIVATE_ROUTE.matcher(remote).matches())) {
                    throw new IllegalStateException("Plaintext Remoting broker route must stay on loopback");
                }
                super.doBeforeRequest(remote, request);
            }
        };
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

    // Remoting PullConsumer is deliberately used instead of a background prefetcher.
    @SuppressWarnings("deprecation")
    private static final class Demand {
        final DefaultMQPullConsumer client;
        final String topic, bridge, token;
        final org.apache.rocketmq.client.impl.factory.MQClientInstance factory;
        final boolean fromMin;
        int cursor;

        Demand(String group, RPCHook hook, String topic, String endpoint, boolean tls,
               String instance, String bridge, String token) {
            this.topic = topic;
            this.bridge = bridge;
            this.token = token;
            fromMin = "true".equals(System.getenv("GSPLAT_MQ_AGENT_FROM_MIN"));
            client = new DefaultMQPullConsumer(group, hook);
            configure(client, endpoint, tls, instance);
            client.setMessageModel(MessageModel.CLUSTERING);
            client.setEnableRebalance(true);
            client.setConsumerPullTimeoutMillis(2000);
            client.getRegisterTopics().add(topic);
            // Never flush a cached offset over a newer acknowledgement from another host.
            factory = MQClientManager.getInstance().getOrCreateMQClientInstance(client, hook);
            client.setOffsetStore(new RemoteBrokerOffsetStore(factory, group) {
                @Override public void persistAll(java.util.Set<MessageQueue> queues) {}
                @Override public void persist(MessageQueue queue) {}
            });
        }

        boolean ready() throws Exception {
            if (client.getDefaultMQPullConsumerImpl().getServiceState() != ServiceState.RUNNING) {
                return false;
            }
            var members = factory.findConsumerIdList(topic, client.getConsumerGroup());
            return members != null && members.contains(factory.getClientId());
        }

        synchronized int poll() throws Exception {
            // Only poll queues assigned to this member by RocketMQ. Empty during
            // startup or when the group has more members than partitions.
            var queues = client.fetchMessageQueuesInBalance(topic).stream().sorted().toList();
            if (queues.isEmpty()) return 200;
            // One partition per call; a malformed head must not block other partitions.
            MessageQueue queue = queues.get(Math.floorMod(cursor++, queues.size()));
            long offset = client.fetchConsumeOffset(queue, true);
            if (offset == -1 && fromMin) offset = client.minOffset(queue);
            if (offset < 0) return 503;
            var batch = client.pull(queue, "*", offset, 1);
            if (batch.getPullStatus() == PullStatus.NO_NEW_MSG) return 200;
            if (batch.getPullStatus() != PullStatus.FOUND || batch.getMsgFoundList().size() != 1
                    || batch.getNextBeginOffset() != offset + 1) return 503;
            var message = batch.getMsgFoundList().get(0);
            if (!client.fetchMessageQueuesInBalance(topic).contains(queue)) return 200;
            if (message.getQueueOffset() != offset ||
                    !deliver(bridge, "tasks", token, message.getKeys(), message.getBody(), false)) {
                return 503;
            }
            // Do not overwrite the next member's progress after a rebalance.
            if (!client.fetchMessageQueuesInBalance(topic).contains(queue)) return 503;
            client.getOffsetStore().updateConsumeOffsetToBroker(queue, offset + 1, false);
            return 204;
        }

        void handle(HttpExchange exchange, byte[] bearer) throws IOException {
            int status = 503;
            try (exchange) {
                String auth = exchange.getRequestHeaders().getFirst("Authorization");
                if (!"POST".equals(exchange.getRequestMethod())
                        || !"/pull".equals(exchange.getRequestURI().toString())) {
                    status = 400;
                } else if (auth == null || !MessageDigest.isEqual(bearer, auth.getBytes(StandardCharsets.UTF_8))) {
                    status = 401;
                } else {
                    try {
                        status = poll();
                    } catch (InterruptedException error) {
                        Thread.currentThread().interrupt();
                    } catch (Exception error) {
                        System.err.println("Demand poll deferred: " + error.getClass().getSimpleName());
                    }
                }
                exchange.sendResponseHeaders(status, -1);
            }
        }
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

    private static volatile long lastSuccess;

    private static boolean healthy() {
        long checked = lastSuccess;
        return checked != 0 && System.nanoTime() - checked < TimeUnit.SECONDS.toNanos(50);
    }

    private static boolean consumerReady(DefaultMQPushConsumer consumer, String topic, boolean broadcast)
            throws Exception {
        var impl = consumer.getDefaultMQPushConsumerImpl();
        if (impl.getServiceState() != ServiceState.RUNNING) {
            return false;
        }
        var client = impl.getmQClientFactory();
        var route = client.getMQClientAPIImpl().getTopicRouteInfoFromNameServer(topic, 5000);
        if (route == null || route.getQueueDatas().isEmpty() || route.getBrokerDatas().isEmpty()) {
            return false;
        }
        // A clustered peer may legitimately have no assigned queues. Check broker membership
        // instead of treating an idle consumer or an empty topic as a broken connection.
        if (!broadcast) {
            var members = client.findConsumerIdList(topic, consumer.getConsumerGroup());
            if (members == null || !members.contains(client.getClientId())) {
                return false;
            }
        }
        boolean assigned = false;
        for (var entry : impl.getRebalanceImpl().getProcessQueueTable().entrySet()) {
            if (!entry.getKey().getTopic().equals(topic) || entry.getValue().isDropped()) {
                continue;
            }
            assigned = true;
            if (entry.getValue().isPullExpired()) {
                return false;
            }
        }
        return !broadcast || assigned;
    }

    public static void main(String[] args) {
        try {
            run(args);
        } catch (Exception failure) {
            // Netty and HTTP threads can outlive main. Never leave a dead consumer listening.
            System.err.println("Remoting startup failed: " + failure.getClass().getSimpleName());
            System.exit(1);
        }
    }

    private static void run(String[] args) throws Exception {
        String sdk = DefaultMQProducer.class.getPackage().getImplementationVersion();
        if (!SUPPORTED_SDK.equals(sdk)) {
            throw new IllegalStateException("Expected Apache RocketMQ Remoting SDK " + SUPPORTED_SDK);
        }
        if (args.length == 1 && args[0].equals("--version")) {
            System.out.println("rocketmq-client " + sdk);
            return;
        }
        if (args.length != 0) {
            throw new IllegalArgumentException("Only --version is supported");
        }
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
        RPCHook hook = credentials(new SessionCredentials(env("USERNAME"), env("PASSWORD")), tls);
        DefaultMQProducer producer = new DefaultMQProducer(id("REMOTING_PRODUCER_GROUP"), hook);
        configure(producer, endpoint, tls, instance + "-result");
        producer.setRetryTimesWhenSendFailed(0); // The durable Python outbox owns retries.
        String mode = System.getenv().getOrDefault("GSPLAT_MQ_CLAIM_AGENT", "0");
        if (!List.of("0", "1").contains(mode)) throw new IllegalArgumentException("Invalid claim mode");
        Demand demand = mode.equals("1") ? new Demand(taskGroup, hook, task, endpoint, tls,
                instance + "-pull", bridge, token) : null;
        DefaultMQPushConsumer tasks = demand != null ? null : consumer(taskGroup, hook, task, endpoint, tls,
                instance + "-task", bridge, token, false);
        DefaultMQPushConsumer cancellations = consumer(cancelGroup, hook, cancel, endpoint, tls,
                instance + "-cancel", bridge, token, true);
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getByName(LOOPBACK), adapterPort), 16);
        byte[] bearer = ("Bearer " + token).getBytes(StandardCharsets.UTF_8);
        server.createContext("/results/", exchange -> publish(exchange, producer, result, bearer));
        if (demand != null) server.createContext("/pull", exchange -> demand.handle(exchange, bearer));
        server.createContext("/health/ready", exchange -> {
            try (exchange) {
                exchange.sendResponseHeaders(healthy() ? 204 : 503, -1);
            }
        });
        ExecutorService executor = Executors.newFixedThreadPool(2);
        server.setExecutor(executor);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            server.stop(0);
            executor.shutdownNow();
            cancellations.shutdown();
            if (demand != null) demand.client.shutdown();
            else tasks.shutdown();
            producer.shutdown();
        }));
        producer.start();
        cancellations.start();
        if (demand != null) demand.client.start();
        else tasks.start();
        server.start();
        System.out.println("Remoting adapter started with rocketmq-client " + sdk);
        boolean previous = false;
        while (true) {
            boolean ready = false;
            try {
                boolean taskReady = demand != null ? demand.ready() : consumerReady(tasks, task, false);
                boolean cancelReady = consumerReady(cancellations, cancel, true);
                var resultRoute = producer.getDefaultMQProducerImpl().getmQClientFactory()
                        .getMQClientAPIImpl().getTopicRouteInfoFromNameServer(result, 5000);
                ready = taskReady && cancelReady && resultRoute != null && !resultRoute.getQueueDatas().isEmpty();
                if (!ready) {
                    System.err.println("Remoting not ready: tasks=" + taskReady + " cancellations=" + cancelReady);
                }
            } catch (InterruptedException interrupted) {
                throw interrupted;
            } catch (Exception failure) {
                System.err.println("Remoting probe failed: " + failure.getClass().getSimpleName());
            }
            lastSuccess = ready ? System.nanoTime() : 0;
            if (ready && !previous) {
                System.out.println("Remoting task membership and cancellation subscription verified");
            }
            previous = ready;
            TimeUnit.SECONDS.sleep(20);
        }
    }
}
