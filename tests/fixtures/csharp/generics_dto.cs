namespace Billing.Models;

public class InvoiceLine
{
    public Guid Id { get; set; }
    public string Description { get; set; }
    public decimal Price { get; set; }
}

public class InvoiceWithLines
{
    public Guid Id { get; set; }
    public List<InvoiceLine> Lines { get; set; }
    public Dictionary<string, decimal> Taxes { get; set; }
}
