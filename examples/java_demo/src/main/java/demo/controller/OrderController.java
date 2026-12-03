package demo.controller;

import demo.service.OrderService;

/**
 * 订单控制器：解析请求 → 调用服务 → 组装响应。
 *
 * <p>不依赖 servlet 容器：输入输出都是普通对象，
 * 便于用 JUnit 直接测试状态码与错误映射（真实分数跑在业务层 + 控制层）。
 */
public class OrderController {

    private final OrderService service;

    public OrderController(OrderService service) {
        this.service = service;
    }

    /** 极简请求：路径 + 查询参数（均为原始字符串）。 */
    public static class Request {
        public final String path;
        public final String qty;
        public final String unitPrice;

        public Request(String path, String qty, String unitPrice) {
            this.path = path;
            this.qty = qty;
            this.unitPrice = unitPrice;
        }
    }

    /** 极简响应：状态码 + JSON 体。 */
    public static class Response {
        public final int status;
        public final String body;

        public Response(int status, String body) {
            this.status = status;
            this.body = body;
        }
    }

    /** 路由分发：仅识别 /checkout，其余 404。 */
    public Response handle(Request req) {
        if ("/checkout".equals(req.path)) {
            return checkout(req);
        }
        return new Response(404, "{\"error\":\"not found\"}");
    }

    private Response checkout(Request req) {
        int qty;
        double price;
        try {
            qty = Integer.parseInt(req.qty);
            price = Double.parseDouble(req.unitPrice);
        } catch (NumberFormatException e) {
            return new Response(400, "{\"error\":\"bad number\"}");
        }
        try {
            double total = service.checkout(qty, price);
            return new Response(200, "{\"total\":" + total + "}");
        } catch (IllegalArgumentException e) {
            return new Response(400, "{\"error\":\"" + e.getMessage() + "\"}");
        }
    }
}
