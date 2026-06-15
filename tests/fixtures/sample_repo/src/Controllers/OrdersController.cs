using Microsoft.AspNetCore.Mvc;
using Sample.Dtos;

namespace Sample.Controllers;

[ApiController]
[Route("api/v1/[controller]")]
public class OrdersController : ControllerBase
{
    [HttpGet("{id}")]
    [ProducesResponseType(typeof(OrderDto), 200)]
    public ActionResult<OrderDto> GetOrder(Guid id)
    {
        throw new NotImplementedException();
    }

    [HttpPost]
    [ProducesResponseType(typeof(OrderDto), 201)]
    public ActionResult<OrderDto> CreateOrder([FromBody] OrderDto request)
    {
        throw new NotImplementedException();
    }
}
