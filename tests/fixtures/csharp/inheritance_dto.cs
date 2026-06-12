namespace Billing.Models;

public class BaseEntity
{
    public Guid Id { get; set; }
    public DateTime CreatedAt { get; set; }
}

public class AuditableInvoice : BaseEntity
{
    public string BillTo { get; set; }
    public decimal Amount { get; set; }
}
