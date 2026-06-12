using Microsoft.AspNetCore.Mvc;

namespace Billing.Api;

public class CreatePaymentRequest
{
    public Guid InvoiceId { get; set; }
    public decimal Amount { get; set; }
}

public class PaymentResponse
{
    public Guid Id { get; set; }
    public string Status { get; set; }
}

[ApiController]
[Route("api/v1/[controller]")]
public class PaymentsController : ControllerBase
{
    [HttpGet("{id}")]
    [ProducesResponseType(typeof(PaymentResponse), 200)]
    public async Task<ActionResult<PaymentResponse>> GetPayment(Guid id)
    {
        return null;
    }

    [HttpPost]
    [ProducesResponseType(typeof(PaymentResponse), 201)]
    public async Task<ActionResult<PaymentResponse>> CreatePayment([FromBody] CreatePaymentRequest request)
    {
        return null;
    }

    [HttpDelete("{id}")]
    [ProducesResponseType(204)]
    public async Task<IActionResult> DeletePayment(Guid id)
    {
        return NoContent();
    }
}
