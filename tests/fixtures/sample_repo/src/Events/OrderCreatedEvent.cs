namespace Sample.Events;

public class OrderCreatedEvent
{
    public Guid OrderId { get; set; }
    public required string CustomerName { get; set; }
    public decimal Total { get; set; }
    public DateTime OccurredAt { get; set; }
}
