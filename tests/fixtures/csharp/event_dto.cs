namespace Billing.Events;

public class PaymentCreatedEvent
{
    public Guid PaymentId { get; set; }
    public Guid InvoiceId { get; set; }
    public decimal Amount { get; set; }
    public DateTime Timestamp { get; set; }
}

public class InvoiceProcessedMessage
{
    public Guid InvoiceId { get; set; }
    public string Status { get; set; }
}
