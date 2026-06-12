namespace Sample.Dtos;

public class OrderDto
{
    public Guid Id { get; set; }
    public required string CustomerName { get; set; }
    public decimal Total { get; set; }
    public string? Notes { get; set; }
}
